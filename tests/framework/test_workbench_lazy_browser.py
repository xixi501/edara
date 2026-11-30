"""The current page stays small; explicit reads retain complete original history."""
from collections import Counter
import json
from urllib.parse import urlsplit

import pytest
pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect

from edara.framework.p1a.db import Database
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.responsibility import read_mandate, write_research_request
from tests.framework.test_workbench_browser import browser, workbench, page


def reads(page):
    seen=[]
    page.on('request',lambda request: seen.append(urlsplit(request.url).path)
        if request.method=='GET' and '/api/runs/' in request.url else None)
    return seen


def seed_history(topic):
    db=Database(topic['path']/'research.db')
    db.execute(
        "CREATE TABLE IF NOT EXISTS policy_steps ("
        "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
        "observation_sha256 TEXT, action TEXT, role TEXT, decision_json TEXT, status TEXT, error TEXT, "
        "cost_microusd INTEGER DEFAULT 0, action_job_id TEXT, result_json TEXT, observation_json TEXT, created_at TEXT)"
    )
    prefix='{\n  "observation": {\n    "full_original_text": "'
    # Put a Unicode pair at the nominal first display-page boundary.
    marker='A'*(64*1024-len(prefix)-1)+'🧪'+(' source-bound detail '*4000)+' ORIGINAL_LAST_END_𠮷'
    try:
        with db.transaction() as conn:
            for number in range(24):
                conn.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,result_json,observation_json,created_at) "
                    "VALUES(?,?,?,?,?,'inspect',?,'done',?,?,'fixture')",(f'lazy-step-{number:02}','lazy-history',number,f'lazy-{number:02}',
                    'fixed-sha',json.dumps({'action':'inspect','reason':'Saved historical decision '+str(number)}),
                    json.dumps({'saved_result':number}),json.dumps({'full_original_text':marker,'ordinal':number})))
        return marker,db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']
    finally:db.close()


def test_overview_never_prefetches_history_and_explicit_pages_keep_original_detail(page,workbench):
    marker,op_count=seed_history(workbench.alpha)
    seen=reads(page)
    with page.expect_response(lambda response: response.url.endswith('/workbench-state')) as first:
        page.goto(workbench.route('process'))
    page.get_by_test_id('process-audit-summary').click()
    expect(page.get_by_test_id('workbench-history')).to_be_visible()
    snapshot=first.value.json()
    assert snapshot['schema_version']=='workbench/v2'
    if not snapshot['runtime']['executions'] and snapshot['runtime']['execution_count']:
        expect(page.get_by_test_id('runtime-status')).to_contain_text('当前无运行')
    assert marker not in json.dumps(snapshot)
    assert all('/workbench-history' not in path and not path.endswith(('/experiment-state','/policy/observation','/resource-inventory')) for path in seen)
    assert page.get_by_test_id('history-detail').count()==0
    page.get_by_test_id('workbench-history').click()
    expect(page.get_by_test_id('history-detail')).to_have_count(20)
    assert marker not in page.locator('#drawer-content').inner_text()
    page.get_by_test_id('history-next').click()
    expect(page.get_by_test_id('history-detail')).to_have_count(24)
    with page.expect_response(lambda response: '/policy/decisions/lazy-step-' in response.url) as detail:
        page.get_by_test_id('history-detail').first.click()
    original=detail.value.json()
    expect(page.get_by_test_id('history-field')).to_have_count(len(original))
    assert page.locator('#drawer-content pre').count()==0
    assert marker not in page.locator('#drawer-content').inner_text()
    observation=page.locator('[data-history-field="observation"]')
    page.evaluate("""()=>{
      const original=JSON.stringify;window.__historySerializations=0;
      JSON.stringify=function(value,...args){if(value&&Object.hasOwn(value,'observation')&&value.observation?.full_original_text)window.__historySerializations++;return original.call(this,value,...args);};
    }""")
    observation.locator('summary').click()
    expect(observation.locator('pre')).to_be_attached()
    assert page.locator('#drawer-content pre').count()==1
    def collect_pages(field):
        previous=field.get_by_test_id('history-field-previous')
        while previous.count() and previous.is_enabled():previous.click()
        chunks=[]
        while True:
            piece=field.get_by_test_id('history-field-text').text_content()
            assert len(piece.encode('utf-16-le'))//2<=64*1024
            piece.encode('utf-8')  # No split surrogate is placed in a text node.
            chunks.append(piece)
            following=field.get_by_test_id('history-field-next')
            if not following.count() or not following.is_enabled():break
            following.click()
        return ''.join(chunks)
    expected=json.dumps({'observation':original['observation']},ensure_ascii=False,indent=2)
    assert collect_pages(observation)==expected
    expect(observation.locator('pre')).to_contain_text('ORIGINAL_LAST_END_𠮷')
    assert page.evaluate('window.__historySerializations')==1
    with page.expect_download() as downloaded:
        observation.get_by_test_id('history-field-download').click()
    from pathlib import Path
    assert Path(downloaded.value.path()).read_text(encoding='utf-8')==expected
    for key,value in original.items():
        field=page.locator('[data-history-field='+json.dumps(key)+']')
        if field.get_attribute('open') is None:field.locator('summary').click()
        expect(field.locator('pre')).to_be_attached()
        assert json.loads(collect_pages(field))=={key:value}
    assert page.evaluate('window.__historySerializations')==1
    assert len([p for p in seen if '/policy/decisions/lazy-step-' in p])==1
    db=Database(workbench.alpha['path']/'research.db')
    try:
        assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']==op_count
        saved=db.fetchone("SELECT observation_json FROM policy_steps WHERE step_id='lazy-step-23'")
        assert json.loads(saved['observation_json'])['full_original_text']==marker
    finally:db.close()


def test_experiment_details_are_requested_only_after_expansion(page,workbench):
    seen=reads(page)
    page.goto(workbench.route('process'))
    page.get_by_test_id('process-audit-summary').click()
    expect(page.get_by_test_id('open-experiment-history')).to_be_visible()
    assert not any(p.endswith('/experiment-state') for p in seen)
    page.get_by_test_id('open-experiment-history').click()
    expect(page.get_by_test_id('experiment-section-overview')).to_be_visible()
    assert len([p for p in seen if p.endswith('/experiment-state')])==1
    page.locator('#drawer-close').click()
    with page.expect_response(lambda response: response.url.endswith('/workbench-state')):
        page.locator('#refresh').click()
    if page.get_by_test_id('process-audit-details').get_attribute('open') is None:
        page.get_by_test_id('process-audit-summary').click()
    expect(page.get_by_test_id('open-experiment-history')).to_be_visible()
    assert len([p for p in seen if p.endswith('/experiment-state')])==1


def test_full_diagnostic_snapshot_is_only_loaded_by_explicit_history_button(page,workbench):
    requested=[]
    page.on('request',lambda item:requested.append(item.url) if item.method=='GET' else None)
    with page.expect_response(lambda response: response.url.endswith('/workbench-state')) as current:
        page.goto(workbench.route('process'))
    expect(page.get_by_test_id('open-full-history')).to_have_count(0)
    assert 'full_view_url' not in current.value.json()['history']
    retired = page.request.get(workbench.url + f"/api/runs/{workbench.alpha['run']}/workbench-state?view=full")
    assert retired.status == 410
    ledger_endpoint = workbench.url + current.value.json()['history']['ledger_url']
    assert ledger_endpoint not in requested
    page.get_by_test_id('process-audit-summary').click()
    with page.expect_response(lambda response: response.url == ledger_endpoint) as ledger_resp:
        page.get_by_test_id('open-ledger-history').click()
    assert page.locator('#drawer-content pre').count()==0
    expect(page.get_by_test_id('history-field')).to_have_count(len(ledger_resp.value.json()))
    assert requested.count(ledger_endpoint)==1


def test_answered_request_and_contract_history_stay_available_without_prefetch(page,workbench):
    db=Database(workbench.alpha['path']/'research.db')
    try:
        mandate=read_mandate(db.conn)['mandate_version']
        with db.transaction() as conn:
            pending=write_research_request(conn,{'status':'needs_user_decision','question':'Which preserved comparison applies?',
                'reason':'Keep the exact historical user decision','expected_mandate_version':mandate,
                'idempotency_key':'lazy-request','options':['Original comparison']})
    finally:db.close()
    endpoint=workbench.url+'/api/runs/'+workbench.alpha['run']+'/research-requests/'+pending['request_id']+'/responses'
    response=page.request.post(endpoint,data={'expected_mandate_version':mandate,'idempotency_key':'lazy-response',
        'answer':'The complete original answer remains available.','actor':'fixture'})
    assert response.ok,response.text()
    seen=reads(page);page.goto(workbench.route('overview'))
    page.get_by_test_id('process-audit-summary').click()
    expect(page.get_by_test_id('open-request-history')).to_be_visible()
    assert page.get_by_test_id('research-answer').count()==0
    assert not any(p.endswith(('/research-requests','/topic-contract/versions','/ledger')) for p in seen)
    page.get_by_test_id('open-request-history').click()
    page.locator('[data-history-field="responses"] summary').click()
    expect(page.locator('#drawer-content')).to_contain_text('The complete original answer remains available.')
    page.locator('#drawer-close').click()
    page.get_by_test_id('open-contract-history').click()
    page.locator('[data-history-field="versions"] summary').click()
    expect(page.locator('#drawer-content')).to_contain_text(workbench.alpha['contract']['version_id'])
    assert len([p for p in seen if p.endswith('/research-requests')])==1
    assert len([p for p in seen if p.endswith('/topic-contract/versions')])==1
    assert not any(p.endswith('/ledger') for p in seen)


def test_candidate_summaries_open_exact_science_and_execution_config_is_lazy(page,workbench):
    db=Database(workbench.alpha['path']/'research.db')
    try:
        runtime=RuntimeService(db.conn);runtime.initialize()
        execution=runtime.submit({'kind':'policy','policy_run_id':'lazy-paused'},idempotency_key='lazy-paused',
            config={'mode':'fake','frozen_detail':'Original exact execution configuration'},budget_microusd=1000)
        runtime.control(execution['execution_id'],'pause',expected_control_revision=0,idempotency_key='pause-lazy')
    finally:db.close()
    seen=reads(page)
    page.goto(workbench.route('candidates'))
    expect(page.get_by_test_id('candidate-card')).to_have_count(2)
    expect(page.get_by_test_id('candidate-card').first).to_contain_text(workbench.alpha['good']['payload']['mechanism'])
    details=[p for p in seen if '/versions/' in p]
    assert len(details)==2 and max(Counter(details).values())==1
    assert not any(p.endswith(('/research-tree','/atom-evidence')) for p in seen)
    page.get_by_test_id('process-tab-runtime').click()
    expect(page.get_by_test_id('execution-config').first).to_be_visible()
    assert not any(p.endswith('/executions/'+execution['execution_id']) for p in seen)
    page.get_by_test_id('execution-config').first.click()
    expect(page.locator('#drawer-title')).to_have_text('此执行的冻结配置')
    page.get_by_text('配置快照',exact=True).click()
    expect(page.locator('#drawer-content')).to_contain_text('Original exact execution configuration')
    assert len([p for p in seen if p.endswith('/executions/'+execution['execution_id'])])==1


def test_ambiguous_runtime_requires_explicit_detail_and_rechecks_that_execution(page,workbench):
    db=Database(workbench.alpha['path']/'research.db')
    try:
        runtime=RuntimeService(db.conn);runtime.initialize()
        for number in range(2):
            value=runtime.submit({'kind':'policy','policy_run_id':'ambiguous-'+str(number)},
                idempotency_key='ambiguous-'+str(number),config={'mode':'fake'},budget_microusd=1000)
            runtime.control(value['execution_id'],'pause',expected_control_revision=0,idempotency_key='pause-'+str(number))
    finally:db.close()
    page.goto(workbench.route('overview'))
    expect(page.get_by_test_id('runtime-status')).to_contain_text('有多项未结束任务')
    page.get_by_test_id('ambiguous-executions').click()
    expect(page.get_by_test_id('execution-card')).to_have_count(2)
    expect(page.get_by_test_id('execution-card').first.get_by_test_id('control-resume')).to_be_disabled()
    seen=reads(page)
    page.get_by_test_id('execution-detail').first.click()
    expect(page.locator('#drawer-title')).to_have_text('精确执行详情')
    identity=page.locator('#drawer-content [data-execution-id]').get_attribute('data-execution-id')
    posted=[]
    def control(route):
        posted.append(route.request.post_data_json)
        route.fulfill(json={'execution_id':identity,'status':'paused'})
    page.route('**/executions/'+identity+'/controls',control)
    page.locator('#drawer-content').get_by_test_id('control-pause').click()
    expect(page.locator('#toast')).to_contain_text('等待后台确认')
    assert len(posted)==1 and posted[0]['expected_control_revision']==1
    assert len([path for path in seen if path.endswith('/executions/'+identity)])==2
