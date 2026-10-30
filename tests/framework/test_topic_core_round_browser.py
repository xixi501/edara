"""Read-only round switching and deferred Core UI over actual HTTP routes."""
from dataclasses import dataclass
import socket
import threading
import time
from urllib.parse import urlencode

import pytest
pytest.importorskip('playwright.sync_api')
pytest.importorskip('uvicorn')
import uvicorn
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds, topic_core
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_research_rounds import research, initialize, make_round_request, start_round, CAP
from tests.framework.test_research_versions import idea_request, approve, promotion
from tests.framework.test_workbench_browser import browser, page


@dataclass
class FixtureServer:
    url: str
    run: str
    record: dict
    old: dict
    db: object

    def route(self, round_id=None):
        params={'run':self.run}
        if round_id:params['round_id']=round_id
        return self.url+'/#/overview?'+urlencode(params)


@pytest.fixture
def workbench(research,tmp_path,monkeypatch):
    db,service,contract=research
    runtime,science=initialize(db,service,contract)
    old=service.create_version(idea_request(contract));approve(db,service,old)
    service.promote(promotion(service,old))
    with execution_scope(db,kind='policy',source='cli',actor='fixture-user',config={'mode':'fake'},budget_microusd=CAP) as execution:
        runtime.finish(execution['execution_id'],'waiting',result={'status':'needs_user_decision'})
    proposal=research_rounds.preview(db.conn,make_round_request(db,service,contract,predecessor=execution['execution_id']))
    record=start_round(db,proposal)
    def forbidden(*args,**kwargs):raise AssertionError('The browser cannot call a real scientific model')
    monkeypatch.setattr('edara.framework.p1a.client.LiveModelClient.complete_json',forbidden)
    app=create_app([db.path.parent],data_root=tmp_path/'ui-data')
    monkeypatch.setattr(app.state.policy_workers,'start',forbidden)
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM);sock.bind(('127.0.0.1',0));sock.listen(128)
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False,lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
    deadline=time.monotonic()+10
    while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.01)
    assert server.started
    try:yield FixtureServer('http://127.0.0.1:'+str(port),Workspace(db.path.parent).run_id,record,old,db)
    finally:
        server.should_exit=True;thread.join(10);sock.close()
        assert not thread.is_alive()


def test_round_switch_keeps_old_reading_and_drafts_out_of_current_round(page,workbench):
    count=workbench.db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    page.goto(workbench.route())
    expect(page.get_by_test_id('research-round-id')).to_have_text(workbench.record['round_id'])
    expect(page.get_by_test_id('research-round-title')).to_have_text('当前研究轮次')
    expect(page.get_by_test_id('topic-core-unestablished')).to_be_visible()
    expect(page.get_by_test_id('continue-reading')).to_have_count(0)
    values=page.evaluate("""async ({run,round})=>{
      const {state,drafts,draftKey,readPosition,rememberReading}=await import('/static/state.js');
      const currentKey=draftKey(run,'idea-a');
      state.round_id='legacy';state.data={round_id:null};
      const oldKey=draftKey(run,'idea-a');
      await drafts.put({key:oldKey,payload:{prediction:'OLD_SCIENTIFIC_DRAFT'},run});
      rememberReading(run,'design',{version_id:'old-scientific-version',payload:{title:'OLD_READ_MARKER'}});
      state.round_id=null;state.data={round_id:round};
      return {currentKey,oldKey,draft:await drafts.get(currentKey),reading:readPosition(run)};
    }""",{'run':workbench.run,'round':workbench.record['round_id']})
    assert values['currentKey']!=values['oldKey']
    assert values.get('draft') is None and values['reading'] is None
    page.get_by_test_id('choose-round').click()
    page.get_by_label('选择研究轮次').select_option('legacy');page.get_by_test_id('view-round').click()
    expect(page.get_by_test_id('research-round-title')).to_have_text('历史轮次 · 只读')
    expect(page.get_by_test_id('new-round')).to_be_disabled()
    expect(page.get_by_test_id('start-round-research')).to_have_count(0)
    assert 'round_id=legacy' in page.url
    expect(page.get_by_test_id('continue-reading')).to_be_visible()
    page.get_by_test_id('choose-round').click()
    page.get_by_label('选择研究轮次').select_option(workbench.record['round_id']);page.get_by_test_id('view-round').click()
    expect(page.get_by_test_id('research-round-title')).to_have_text('当前研究轮次')
    expect(page.get_by_test_id('continue-reading')).to_have_count(0)
    assert 'OLD_READ_MARKER' not in page.locator('#content').inner_text()
    assert workbench.db.fetchone('SELECT COUNT(*) n FROM calls')['n']==count


def test_source_recovery_boundary_explains_autonomous_selection_without_upload(page,workbench,monkeypatch):
    actual=topic_core.projection
    def projection(conn,**kwargs):
        value=actual(conn,**kwargs)
        return {**value,'stage':'core_sources_revision','status':'selecting',
            'source_recovery':{'status':'revision_available','attempts':1,'max_attempts':3,
                'available_candidate_count':7,'context':{'blocked_sources':[
                    {'requested_url':'https://example.org/unavailable.pdf','status':'access_blocked'}]}}}
    monkeypatch.setattr(topic_core,'projection',projection)
    count=workbench.db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    page.goto(workbench.route())
    panel=page.get_by_test_id('source-recovery')
    expect(panel).to_contain_text('系统可通过来源重选与独立审核')
    expect(panel).to_contain_text('来源修订 1 / 3')
    expect(panel).to_contain_text('无需手工提供论文')
    expect(panel).to_contain_text('https://example.org/unavailable.pdf')
    assert workbench.db.fetchone('SELECT COUNT(*) n FROM calls')['n']==count


def test_core_counts_and_full_detail_are_distinct_and_loaded_on_demand(page,workbench,monkeypatch,tmp_path):
    actual=topic_core.projection
    # Render-contract fixture only; no accepted scientific state is written.
    def projection(conn,*,round_id=None,detail=False):
        if research_rounds.scope_id(conn)!=workbench.record['round_id']:
            return actual(conn,round_id=round_id,detail=detail)
        return {'protocol':research_rounds.POLICY,'round_id':workbench.record['round_id'],'core_set_id':'render-core',
          'status':'exploring','stage':'core_exploration','counts':{'required':3,'reviewed':1,'sufficient':1,'gap':0,'pending':2,'technical_wait':0,'evidence_units':16},
          'paper_counts':{'accepted':2,'supporting':3,'rejected':1,'deferred':0},'blocking_reasons':['topic_core_exploration_required'],
          'usable_for_idea':False,'members':[{'atom_id':'e1','proposition':'FULL_CORE_DETAIL_MARKER','role':'core','state':'sufficient'}],
          'paper_selection':{'reason':'SOURCE_SELECTION_DETAIL_MARKER'},'reviews':[{'reason':'INDEPENDENT_ASSESSMENT_DETAIL_MARKER'}],
          'source_selection':{'policy':{'protocol':'topic-core-sources/v1','max_sources':12},
              'status':'accepted','limit':12,'candidate_count':87,'relevant_count':85,
              'selected_count':12,'auxiliary_count':1,'reserve_count':0,'unselected_count':74,'noncore_count':75,'draft_id':'source-draft',
              'review_id':'source-review','review_status':'accepted',
              'processing':{'required':12,'processed':10,'pending':2,'technical_wait':1},
              'items':[{'candidate_id':'seed','title':'SELECTED_SOURCE_DETAIL','source':'original_input',
                  'role':'core','parsed':True,'processed':True,'reason':'SELECTION_REASON_DETAIL',
                  'technical_approach':'COVERAGE_DETAIL','rq_ids':['rq-1'],'limitations':['SOURCE_LIMIT_DETAIL']},
                  {'candidate_id':'aux','title':'AUXILIARY_SOURCE_DETAIL','role':'auxiliary',
                   'selection_origin':'model','reason':'REPEAT_REASON_DETAIL'},
                  {'candidate_id':'retained','title':'UNSELECTED_SOURCE_DETAIL','role':'unselected',
                   'selection_origin':'retained_original','original_verdict':'accepted',
                   'original_reason':'ORIGINAL_RELEVANCE_REASON','reason':'SYSTEM_UNSELECTED_NOT_A_NEW_RATING'}],
              'coverage_gaps':['COVERAGE_GAP_DETAIL'],'draft':{'record_id':'source-draft'},
              'review':{'record_id':'source-review','result':{'verdict':'accepted','findings':[{
                  'criterion':'redundancy','candidate_ids':['seed','aux'],'verdict':'accepted','reason':'SOURCE_REVIEW_DETAIL'}]}}}}
    monkeypatch.setattr(topic_core,'projection',projection)
    requests=[]
    page.on('request',lambda r:requests.append(r.url) if r.method=='GET' else None)
    with page.expect_response(lambda r:'/workbench-state' in r.url) as first:page.goto(workbench.route())
    expect(page.get_by_test_id('topic-core-source-candidates')).to_contain_text('相关候选 85 篇 · 候选总数 87 篇')
    expect(page.get_by_test_id('topic-core-source-count')).to_contain_text('本轮核心来源：12 篇 · 上限 12 篇')
    expect(page.get_by_test_id('topic-core-source-progress')).to_contain_text('完成 10 / 12 · 待处理 2 · 技术等待 1')
    expect(page.get_by_test_id('topic-core-source-auxiliary')).to_contain_text('非核心候选 75 · 明确辅助 1 · 明确候补 0')
    expect(page.get_by_test_id('topic-core-source-unselected')).to_contain_text('未列入本次选择 74 篇：沿用原相关性判断。')
    expect(page.get_by_test_id('topic-core-exploration')).to_contain_text('核心 3 · 证据单元 16 · 待处理 2')
    expect(page.get_by_test_id('topic-core-assessment')).to_contain_text('已评估 1 · 充分 1')
    expect(page.get_by_test_id('topic-core-idea-gate')).to_contain_text('尚未满足')
    expect(page.get_by_test_id('atom-search-progress')).to_contain_text('当前绑定依据：尚未选定')
    assert 'FULL_CORE_DETAIL_MARKER' not in first.value.text()
    assert 'SELECTED_SOURCE_DETAIL' not in first.value.text()
    assert 'ORIGINAL_RELEVANCE_REASON' not in first.value.text()
    assert not any('/topic-core' in url for url in requests)
    with page.expect_response(lambda r:'/topic-core' in r.url) as loaded:page.get_by_test_id('open-topic-core').click()
    assert loaded.value.json()['members'][0]['proposition']=='FULL_CORE_DETAIL_MARKER'
    expect(page.locator('#drawer-content')).to_contain_text('FULL_CORE_DETAIL_MARKER')
    expect(page.get_by_test_id('topic-core-source-items-core')).to_contain_text('SELECTED_SOURCE_DETAIL')
    expect(page.get_by_test_id('topic-core-source-items-core')).to_contain_text('原始种子输入 · 已解析 · 已处理')
    expect(page.get_by_test_id('topic-core-source-items-core')).to_contain_text('SELECTION_REASON_DETAIL')
    expect(page.get_by_test_id('topic-core-source-items-core')).to_contain_text('COVERAGE_DETAIL')
    page.get_by_test_id('topic-core-source-items-auxiliary').locator(':scope > summary').click()
    expect(page.locator('#drawer-content')).to_contain_text('AUXILIARY_SOURCE_DETAIL')
    retained=page.get_by_test_id('topic-core-source-items-unselected')
    retained.locator(':scope > summary').click()
    expect(retained).to_contain_text('UNSELECTED_SOURCE_DETAIL')
    expect(retained).to_contain_text('原相关性判断：相关候选')
    expect(retained).to_contain_text('原判断理由：ORIGINAL_RELEVANCE_REASON')
    expect(retained).not_to_contain_text('选择理由：')
    page.locator('#drawer-content').get_by_text('核心来源独立审核',exact=True).click()
    expect(page.locator('#drawer-content')).to_contain_text('SOURCE_REVIEW_DETAIL')
    page.locator('#drawer').evaluate('(node) => { node.scrollTop = 0; }')
    page.locator('#drawer').screenshot(path=str(tmp_path/'core-source-detail.png'),animations='disabled')
    page.locator('#drawer-close').click()
    with page.expect_response(lambda r:'/workbench-state' in r.url):page.locator('#refresh').click()
    expect(page.get_by_test_id('topic-core-idea-gate')).to_contain_text('尚未满足')
    assert sum('/topic-core' in url for url in requests)==1
    page.screenshot(path=str(tmp_path/'core-round.png'),full_page=True,animations='disabled')


@pytest.mark.parametrize('status,review_status', [('drafted',None),('needs_revision','needs_revision')])
def test_source_draft_or_rejected_review_cannot_show_core_completion(page,workbench,monkeypatch,status,review_status):
    actual=topic_core.projection
    def projection(conn,*,round_id=None,detail=False):
        if research_rounds.scope_id(conn)!=workbench.record['round_id']:
            return actual(conn,round_id=round_id,detail=detail)
        return {'protocol':research_rounds.POLICY,'round_id':workbench.record['round_id'],
            'core_set_id':None,'status':'selecting','counts':{},'paper_counts':{'accepted':85},
            'blocking_reasons':['topic_core_sources_review_required'],'usable_for_idea':False,
            'source_selection':{'policy':{'protocol':'topic-core-sources/v1','max_sources':12},
                'status':status,'limit':12,'candidate_count':87,'relevant_count':85,
                'selected_count':3,'auxiliary_count':80,'reserve_count':4,'draft_id':'source-draft',
                'review_id':'source-review' if review_status else None,'review_status':review_status,
                'processing':None,'items':[{'candidate_id':'already-read','role':'core',
                    'source':'original_input','parsed':True,'processed':True}]}}
    monkeypatch.setattr(topic_core,'projection',projection)
    page.goto(workbench.route())
    expect(page.get_by_test_id('topic-core-source-count')).to_contain_text('核心来源草案：3 篇 · 上限 12 篇')
    expect(page.get_by_test_id('topic-core-source-progress')).to_have_count(0)
    expect(page.get_by_test_id('topic-core-source-unestablished')).to_contain_text('来源尚未通过独立审核')
    expect(page.get_by_test_id('topic-core-source-review')).to_contain_text('独立审核：'+('需修订' if review_status else '待审核'))
    expect(page.get_by_test_id('topic-core-idea-gate')).to_contain_text('尚未满足')
    expect(page.get_by_test_id('topic-core-exploration')).to_have_count(0)
