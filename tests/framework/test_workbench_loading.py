"""Measured browser reads and DOM preservation against isolated local services."""
from collections import Counter
import json
import time
from urllib.parse import urlsplit

import pytest

pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect

from tests.framework.test_workbench_browser import browser, page, workbench


def refresh(page):
    page.evaluate("async()=>{const {state}=await import('/static/state.js');await state.refresh();}")


def api_reads(page):
    values = []
    page.on('request', lambda request: values.append(urlsplit(request.url).path + ('?' + urlsplit(request.url).query if urlsplit(request.url).query else ''))
            if request.method=='GET' and '/api/runs/' in request.url else None)
    return values


def test_header_uses_current_paused_task_not_an_old_completed_execution(page, workbench):
    def current_task(route):
        response = route.fetch()
        value = response.json()
        value['policy']['current_task'] = {**(value['policy'].get('current_task') or {}), 'execution_id':'current-paused'}
        value['runtime']['executions'] = [
            {'execution_id':'old-completed','status':'completed','desired_control':'run'},
            {'execution_id':'current-paused','status':'paused','desired_control':'pause'},
            {'execution_id':'other-history','status':'running','desired_control':'run'}]
        route.fulfill(response=response, json=value)
    page.route('**/workbench-state', current_task)
    page.goto(workbench.route('candidates'))
    expect(page.get_by_test_id('runtime-status')).to_contain_text('已暂停')
    expect(page.get_by_test_id('runtime-status')).not_to_contain_text('已完成')


def test_runtime_parallel_reads_unchanged_dom_and_current_authority(page, workbench):
    reads = api_reads(page)
    held = {}
    paths = {'/budget','/experiment-state','/policy/recent-steps','/operations'}
    holding = True

    def hold_independent(route):
        path = urlsplit(route.request.url).path
        suffix = next((p for p in paths if path.endswith(p)), None)
        if holding and suffix:
            held[suffix] = route
        else:
            route.continue_()

    page.route('**/api/runs/**', hold_independent)
    page.goto(workbench.route('runtime'), wait_until='commit')
    deadline = time.monotonic() + 7
    while len(held) < 4 and time.monotonic() < deadline:
        page.wait_for_timeout(25)
    assert set(held)==paths, 'Independent reads must start before any one response is released'
    holding = False
    for route in held.values():
        route.fulfill(response=route.fetch())
    expect(page.get_by_test_id('budget-hold-explanation')).to_be_visible()
    assert len(reads)==5 and max(Counter(reads).values())==1
    assert not any(path.endswith('/policy/observation') for path in reads)
    assert page.locator('#content details:not([open]) pre').count()==0
    history = page.locator('#content details').filter(has=page.get_by_text('授权与费用历史', exact=True))
    history.locator('summary').click()
    expect(history.locator('pre')).to_be_visible()
    page.get_by_label('筛选调用阶段', exact=True).select_option('research_review')
    page.get_by_test_id('page-title').click() if page.get_by_test_id('page-title').count() else page.locator('#page-title').click()
    page.evaluate("""()=>{
      window.__retainedContent=document.querySelector('#content').firstElementChild;
      window.__contentRebuilds=0;
      new MutationObserver(items=>{window.__contentRebuilds+=items.filter(item=>item.target===document.querySelector('#content')&&item.type==='childList').length;})
        .observe(document.querySelector('#content'),{childList:true});
    }""")
    reads.clear()
    refresh(page)
    assert len(reads)==5 and max(Counter(reads).values())==1
    assert page.evaluate("window.__retainedContent===document.querySelector('#content').firstElementChild")
    assert page.evaluate('window.__contentRebuilds')==0
    expect(history).to_have_attribute('open','')
    expect(page.get_by_label('筛选调用阶段', exact=True)).to_have_value('research_review')

    # Fresh budget state must update even though the previous poll kept the DOM.
    response = page.request.post(workbench.url + '/api/runs/' + workbench.alpha['run'] + '/budget/grants?scope_id=topic',
        data={'amount_microusd':100_000,'idempotency_key':'loading-budget-fixture','reason':'Verify fresh displayed authorization','actor':'fixture'})
    assert response.ok, response.text()
    authority = page.request.get(workbench.url + '/api/runs/' + workbench.alpha['run'] + '/budget?scope_id=topic').json()
    reads.clear(); refresh(page)
    assert len(reads)==5 and max(Counter(reads).values())==1
    expect(page.get_by_test_id('budget-status')).to_contain_text(f"${authority['available_microusd'] / 1e6:.4f}")
    expect(page.get_by_label('筛选调用阶段', exact=True)).to_have_value('research_review')
    expect(history).to_have_attribute('open','')

    page.get_by_role('button', name='追加授权额度', exact=True).click()
    page.get_by_label('追加额度（美元）').fill('0.12')
    page.get_by_label('预算授权原因').fill('A local unfinished draft')
    failed = True
    def unavailable(route):
        if failed:
            route.fulfill(status=503,json={'detail':{'message':'Fixed temporary snapshot failure'}})
        else:
            route.continue_()
    page.route('**/workbench-state', unavailable)
    refresh(page)
    expect(page.get_by_test_id('grant-budget')).to_be_disabled()
    expect(page.get_by_label('预算授权原因')).to_have_value('A local unfinished draft')
    expect(page.locator('#notice')).to_contain_text('写操作已禁用')
    failed = False; refresh(page)
    expect(page.get_by_test_id('grant-budget')).to_be_enabled()
    expect(page.get_by_label('追加额度（美元）')).to_have_value('0.12')
    print(json.dumps({'runtime_reads_per_refresh':5,'parallel_child_reads':4,'duplicate_reads':0,
                      'unchanged_content_rebuilds':0,'filters_and_expansion_preserved':True,'failed_snapshot_write_disabled':True}))


def test_review_detail_read_once_and_lazy_serialization(page, workbench):
    reads = api_reads(page)
    identity = workbench.alpha['blocked']['version_id']
    page.goto(workbench.route('reviews',version=identity))
    expect(page.get_by_test_id('reviewer-vote').first).to_be_visible()
    detail = '/api/runs/' + workbench.alpha['run'] + '/versions/' + identity
    assert Counter(reads)[detail]==1
    assert len(reads)==4 and max(Counter(reads).values())==1
    result = page.evaluate("""async()=>{
      const {details}=await import('/static/dom.js');let reads=0;
      const value={get body(){reads++;return 'Saved body '.repeat(10000);}};
      const node=details('Large saved body fixture',value);document.querySelector('#content').append(node);
      window.__lazyProbe={node,get reads(){return reads;}};
      return {reads,pre:node.querySelectorAll('pre').length};
    }""")
    assert result=={'reads':0,'pre':0}
    page.get_by_text('Large saved body fixture', exact=True).click()
    page.wait_for_function('window.__lazyProbe.reads===1')
    assert page.evaluate('window.__lazyProbe.node.querySelectorAll("pre").length')==1
    reads.clear(); refresh(page)
    assert len(reads)==4 and Counter(reads)[detail]==1
    assert page.evaluate('window.__lazyProbe.node.isConnected')
    assert page.evaluate('window.__lazyProbe.reads')==1
    print(json.dumps({'review_reads_per_refresh':4,'version_detail_reads':1,'closed_detail_serializations':0,
                      'first_open_serializations':1,'unchanged_refresh_reserializations':0}))


def test_current_prepared_path_header_is_distinct_from_recommendation(page, workbench):
    tree = {}
    def prepared_projection(route):
        response = route.fetch(); data = response.json()
        selected = data['research']['current_selection']['version_id']
        plan = {**data['research']['artifacts'][0], 'version_id':'loading-plan', 'artifact_id':'loading-plan',
                'kind':'experiment_plan','payload':{'objective':'The prepared current path'},
                'eligibility':{'qualification':'eligible'},'dependencies':[]}
        data['research']['artifacts'].append(plan)
        data['policy']['research_tree']={'enabled':True,'status':'preparation_ready','active_path':['current'],
            'active_version_ids':[plan['version_id']],'final_version_id':plan['version_id'],
            'branches':[{'branch_id':'other','status':'unexplored','version_id':selected,'priority':1},
                        {'branch_id':'current','status':'preparation_ready','version_id':plan['version_id'],'priority':2}]}
        tree.update(data['policy']['research_tree'])
        data['policy']['conclusions']=[{'status':'preparation_ready','version_id':plan['version_id'],
                                      'current_applicable':True,'reason':'Fixed prepared projection','scope':'Preparation only'}]
        route.fulfill(response=response,json=data)
    page.route('**/workbench-state', prepared_projection)
    page.route('**/research-tree', lambda route: route.fulfill(json=tree))
    page.goto(workbench.route('candidates'))
    expect(page.get_by_test_id('scientific-status')).to_contain_text('实验准备已完成，等待执行授权')
    expect(page.get_by_test_id('research-branch')).to_have_count(0)
    page.get_by_test_id('open-research-tree').click()
    expect(page.get_by_test_id('research-branch').first).to_have_attribute('data-branch-id','current')
    expect(page.get_by_test_id('page-content')).to_contain_text('当前推荐')
    expect(page.locator('#drawer-content')).to_contain_text('未探索')


def test_inline_answer_restored_after_changed_snapshot_submits_the_retained_value(page, workbench):
    from edara.framework.p1a.db import Database
    from edara.framework.experiments.responsibility import read_mandate, write_research_request

    db = Database(workbench.alpha['path'] / 'research.db')
    try:
        with db.transaction() as conn:
            saved = write_research_request(conn, {'status':'needs_user_decision','question':'Which bounded comparison should be prioritized?',
                'reason':'Keep an explicit fixture research decision','expected_mandate_version':read_mandate(db.conn)['mandate_version'],
                'idempotency_key':'loading-answer-fixture','options':['Keep the original comparison']})
    finally:
        db.close()
    page.goto(workbench.route('overview'))
    answer = page.get_by_test_id('research-answer')
    expect(answer).to_be_visible()
    value = 'Keep the original comparison and its recorded limits.'
    answer.fill(value);page.locator('#page-title').click()
    page.evaluate("window.__answerBefore=document.querySelector('[data-testid=research-answer]')")
    response = page.request.post(workbench.url + '/api/runs/' + workbench.alpha['run'] + '/budget/grants?scope_id=topic',
        data={'amount_microusd':1000,'idempotency_key':'loading-answer-budget','reason':'Change a real displayed snapshot','actor':'fixture'})
    assert response.ok, response.text()
    refresh(page)
    assert page.evaluate("window.__answerBefore!==document.querySelector('[data-testid=research-answer]')")
    expect(answer).to_have_value(value)
    with page.expect_request(lambda request: '/research-requests/' in request.url and request.url.endswith('/responses')) as sent:
        page.get_by_test_id('save-research-answer').click()
    assert sent.value.post_data_json['answer']==value
    expect(page.get_by_test_id('page-content')).to_contain_text('回答已保存')
