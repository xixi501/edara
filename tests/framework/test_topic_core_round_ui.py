"""Round/Core UI adapters reuse local R2 commands and authoritative read scopes."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds, topic_core
from edara.framework.policy.science import PolicyScienceService
from edara.framework.ui.profiles import ProfileStore
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_research_rounds import research, initialize, make_round_request, CAP
from tests.framework.test_research_versions import idea_request, approve, promotion


def endpoint(db):
    return '/api/runs/'+Workspace(db.path.parent).run_id


def start_via_http(client, db, request, key='ui-round'):
    preview=client.post(endpoint(db)+'/rounds/preview',json=request)
    assert preview.status_code==200,preview.text
    assert preview.json()['applicable'],preview.text
    result=client.post(endpoint(db)+'/rounds/start',json={'preview':preview.json(),'idempotency_key':key,
        'execution_context':{'source':'human','actor':'user',
            **({'round_id':request['expected_round_id']} if request['expected_round_id'] else {})}})
    assert result.status_code==200,result.text
    return result.json(),preview.json()


def test_round_preview_and_start_send_no_models_and_do_not_grant_budget(research,tmp_path,monkeypatch):
    db,service,contract=research
    request=make_round_request(db,service,contract)
    calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    before=RuntimeService(db.conn).budget()
    forbidden=lambda *a,**k:pytest.fail('Round creation cannot dispatch a scientific worker')
    app=create_app([db.path.parent],data_root=tmp_path/'ui-data')
    monkeypatch.setattr(app.state.policy_workers,'start',forbidden)
    with TestClient(app) as client:
        record,preview=start_via_http(client,db,request)
        repeated=client.post(endpoint(db)+'/rounds/start',json={'preview':preview,'idempotency_key':'ui-round',
            'execution_context':{'source':'human','actor':'user'}})
        assert repeated.status_code==200 and repeated.json()==record
        current=client.get(endpoint(db)+'/workbench-state').json()
        assert current['round_id']==current['active_round_id']==record['round_id']
        assert current['historical'] is False
        assert current['research']['artifacts']==[] and current['runtime']['executions']==[]
        assert current['policy']['topic_core']['status']=='not_created'
        assert current['policy']['topic_core']['core_set_id'] is None
        assert current['policy']['topic_core']['usable_for_idea'] is False
        assert current['policy']['research_tree']['status']=='selecting'
        assert current['budget']==before
        assert client.get(endpoint(db)+'/topic-core?round_id='+record['round_id']).status_code==200
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls
    assert RuntimeService(db.conn).budget()==before
    assert not db.fetchone("SELECT 1 FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE json_extract(j.payload,'$.kind')='policy'")


def test_current_round_excludes_old_science_but_legacy_history_and_review_stay_readable(research,tmp_path):
    db,service,contract=research
    runtime,science=initialize(db,service,contract)
    old=service.create_version(idea_request(contract))
    qualification=approve(db,service,old)
    service.promote(promotion(service,old))
    science.focus(old['version_id'],expected_focus_revision=0,idempotency_key='old-focus',reason='Keep the original scientific focus.')
    with execution_scope(db,kind='policy',source='cli',actor='fixture-user',config={'mode':'fake'},budget_microusd=CAP) as predecessor:
        runtime.finish(predecessor['execution_id'],'waiting',result={'status':'needs_user_decision'})
    request=make_round_request(db,service,contract,predecessor=predecessor['execution_id'])
    protected={table:[tuple(row) for row in db.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')]
        for table in ('research_versions','research_review_bundles','research_review_attempts','research_selection')}
    with TestClient(create_app([db.path.parent],data_root=tmp_path/'ui-data')) as client:
        record,_=start_via_http(client,db,request)
        current=client.get(endpoint(db)+'/workbench-state').json()
        assert current['research']['artifacts']==[]
        assert current['research']['current_selection'] is None
        assert current['runtime']['executions']==[]
        page=client.get(endpoint(db)+'/workbench-history?collection=versions&limit=2').json()
        assert page['total']==0 and page['items']==[]
        legacy=client.get(endpoint(db)+'/workbench-state?round_id=legacy').json()
        assert legacy['round_id'] is None and legacy['active_round_id']==record['round_id']
        assert legacy['historical'] and legacy['ui_actions']==[]
        assert legacy['research']['artifacts'][0]['version_id']==old['version_id']
        assert all(not e['available_actions'] for e in legacy['runtime']['executions'])
        history=client.get(endpoint(db)+'/workbench-history?collection=versions&limit=2&round_id=legacy').json()
        assert history['total']==1 and history['items'][0]['id']==old['version_id']
        detail=client.get(endpoint(db)+'/versions/'+old['version_id']+'?round_id=legacy').json()
        assert detail['ui_actions']==[] and detail['eligibility']['qualification']=='eligible'
        bundle=client.get(endpoint(db)+'/versions/'+old['version_id']+'/reviews?round_id=legacy').json()
        assert bundle['bundles']
        stale=client.post(endpoint(db)+'/artifacts/'+old['artifact_id']+'/versions',json={
            'artifact_id':old['artifact_id'],'kind':'idea','payload':old['payload'],'expected_head':old['version_id'],
            'topic_contract_version':contract['version_id'],'idempotency_key':'old-pending','reason':'Do not rebind an old pending command.',
            'execution_context':{'source':'human','actor':'user'}})
        assert stale.status_code in {409,422}
    assert protected=={table:[tuple(row) for row in db.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')] for table in protected}
    assert runtime.get_execution(predecessor['execution_id'])['status']=='waiting'


def test_round_starting_policy_is_explicit_and_requires_matching_current_round(research,tmp_path,monkeypatch):
    db,service,contract=research
    app=create_app([db.path.parent],data_root=tmp_path/'ui-data')
    profile=app.state.profile_store.save_execution('new-v2',{'mode':'fake','evidence_search_policy':research_rounds.POLICY,
        'authorization_scope':'research_plan','research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'}},
        expected_version=None,idempotency_key='v2-profile')
    captured=[]
    monkeypatch.setattr(app.state.policy_workers,'start',lambda workspace,config,**kwargs:
        captured.append(deepcopy(config)) or {'status':'captured-not-sent'})
    with TestClient(app) as client:
        record,_=start_via_http(client,db,make_round_request(db,service,contract))
        params={'mode':'fake','execution_profile_version':profile['version_id'],'budget_microusd':CAP,'idempotency_key':'explicit-start'}
        missing=client.post(endpoint(db)+'/policy-runs/start',json=params)
        assert missing.status_code==422 and not captured
        stale=client.post(endpoint(db)+'/policy-runs/start',json={**params,'round_id':'round-does-not-exist'})
        assert stale.status_code==422 and not captured
        started=client.post(endpoint(db)+'/policy-runs/start',json={**params,'round_id':record['round_id']})
        assert started.status_code==202,started.text
        assert captured[-1]['round_id']==record['round_id']
        assert captured[-1]['evidence_search_policy']==research_rounds.POLICY
        assert captured[-1].get('engineering_predecessor_execution_id') is None


def test_topic_core_summary_and_detail_are_separate_from_reference_closure(research,tmp_path,monkeypatch):
    db,service,contract=research
    app=create_app([db.path.parent],data_root=tmp_path/'ui-data')
    requested=[]
    def projection(conn,*,round_id=None,detail=False):
        requested.append(detail)
        result={'protocol':research_rounds.POLICY,'round_id':round_id,'status':'exploring','stage':'atom_assessment',
            'core_set_id':'core-fixture','counts':{'required':3,'reviewed':2,'sufficient':1,'gap':1,'pending':1,'technical_wait':0,'evidence_units':5},
            'paper_counts':{'accepted':2,'supporting':1,'rejected':1,'deferred':1},
            'blocking_reasons':['core_member_pending'],'usable_for_idea':False,
            'source_selection':{'policy':{'protocol':'topic-core-sources/v1','max_sources':12},
                'status':'accepted','limit':12,'candidate_count':87,'relevant_count':85,
                'selected_count':12,'auxiliary_count':1,'reserve_count':0,'unselected_count':74,'noncore_count':75,
                'draft_id':'sources-draft','review_id':'sources-review','review_status':'accepted',
                'counts':{'core':12,'auxiliary':1,'reserve':0,'unselected':74},
                'processing':{'required':12,'processed':10,'pending':2,'technical_wait':1},
                'selected_candidate_ids':['source-detail-only'],
                'items':[{'candidate_id':'source-detail-only','reason':'DEFERRED_SOURCE_DETAIL'*1000}],
                'draft':{'packet':'DEFERRED_SOURCE_DETAIL'*1000},
                'review':{'result':'DEFERRED_SOURCE_DETAIL'*1000}}}
        result.update(members=[{'atom_id':'e1','note':'DEFERRED_CORE_DETAIL'*1000}],
            operations=[{'packet':'DEFERRED_CORE_DETAIL'*1000}])
        if detail:result.update(paper_selection=[],reviews=[])
        return result
    monkeypatch.setattr(topic_core,'projection',projection)
    with TestClient(app) as client:
        record,_=start_via_http(client,db,make_round_request(db,service,contract))
        response=client.get(endpoint(db)+'/workbench-state')
        assert response.status_code==200,response.text
        assert 'DEFERRED_CORE_DETAIL' not in response.text and True not in requested
        assert 'DEFERRED_SOURCE_DETAIL' not in response.text and 'source-detail-only' not in response.text
        core=response.json()['policy']['topic_core']
        assert core['counts']['required']==3 and core['counts']['sufficient']==1
        sources=core['source_selection']
        assert sources['relevant_count']==85 and sources['selected_count']==sources['limit']==12
        assert sources['processing']=={'required':12,'processed':10,'pending':2,'technical_wait':1}
        assert sources['review_status']=='accepted'
        assert sources['unselected_count']==74 and sources['noncore_count']==75
        assert sources['counts']=={'core':12,'auxiliary':1,'reserve':0,'unselected':74}
        assert not {'draft','review','items','selected_candidate_ids'} & set(sources)
        assert response.json()['policy']['search_obligations']['atoms']['required']==0
        detail=client.get(core['detail_url']).json()
        assert detail['members'][0]['atom_id']=='e1' and requested[-1] is True
        assert detail['source_selection']['items'][0]['candidate_id']=='source-detail-only'
        assert 'DEFERRED_SOURCE_DETAIL' in detail['source_selection']['review']['result']


def test_new_topic_default_v2_and_old_profile_bytes_are_not_upgraded(tmp_path):
    app=create_app([],data_root=tmp_path/'ui-data')
    old=app.state.profile_store.save_execution('legacy',{'mode':'fake','evidence_search_policy':'topic-first-atom/v1'},
        expected_version=None,idempotency_key='old')
    before=deepcopy(old['payload'])
    with TestClient(app) as client:
        created=client.post('/api/topics',data={'topic':'An independent new Topic','mode':'scout'})
        assert created.status_code==200,created.text
        assert created.json()['evidence_search_policy']==research_rounds.POLICY
        run=created.json()['run_id']
        preview=client.post('/api/runs/'+run+'/rounds/preview',json={})
        assert preview.status_code==200 and preview.json()['blocking_reasons']==['bootstrap_required']
    stored=app.state.profile_store._read(old['version_id'],'execution',app.state.profile_store._index())
    assert stored['payload']==before
