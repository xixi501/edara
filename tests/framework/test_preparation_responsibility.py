"""System preparation responsibilities, using fixed responses and temporary SQLite."""
from copy import deepcopy
import json
import httpx
import pytest
from pydantic import ValidationError
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import validate_preparation_output
from edara.framework.experiments.responsibility import POLICY, design_tasks, external_gaps
from edara.framework.experiments.preparation_tools import tool_schemas
from edara.framework.experiments.resources import ResourceService
from edara.framework.experiments import store
from edara.framework.policy import reopening
from edara.framework.policy.plan_revision import LOCKED_FIELDS
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_experiment_effects import job
from tests.framework.test_research_versions import approve, research
from tests.framework.test_preparation_loop import prepare_authority, config, ReceiptBackend
from tests.framework.experiment_fixture import JSONClient, implementation


def _plan_author_output(packet, payload):
    if packet.get('author_contract_version') not in {'experiment-plan-design/v3', 'experiment-plan-design/v4'}:
        return payload
    value = deepcopy(payload)
    value['resource_requirements'] = {'model_api': [], 'compute': [], 'access': []}
    value.pop('design_contract', None)
    if packet.get('base_version_id'):
        return {
            'base_version_id': packet['base_version_id'],
            'replacements': {k: v for k, v in value.items() if k not in LOCKED_FIELDS and v != packet['target'].get(k)},
            'reason': 'Resolve the exact independently reviewed design findings.',
        }
    return value


def packet(owned=True):
    return {'protocol':'experiment-preparation/v1','plan_version_id':'plan','plan':{'protocol':[]},
            'tool_schemas':tool_schemas(),**({'responsibility_policy':POLICY} if owned else {})}


def test_new_design_task_has_no_legacy_replay_authority():
    value={'action':'needs_design','reason':'Specify the reviewed design details',
           'design_task':{'question':'Choose a justified precision target','required_outputs':['A prospective sample-size rationale']}}
    assert validate_preparation_output(value,packet())['action']=='needs_design'
    with pytest.raises((FrameworkError,ValidationError)):
        validate_preparation_output(value,packet(False))
    with pytest.raises((FrameworkError,ValidationError)):
        validate_preparation_output({'action':'needs_resources','reason':'Supply generated results',
            'requirements':[{'need_id':'results','kind':'material','reason':'Supply a report'}]},packet())


def test_external_resources_are_checked_against_real_catalogue_not_artifact_labels():
    catalogue={'entries':[{'id':str(i),'kind':'model','authorized':True,'available':True,'model_identity':str(i),
        'capabilities':{},'credential':{'configured':True}} for i in range(3)],'inventory_sha256':'fixture'}
    need={'capability':'model_api','blocking_action':'model_binding','resource':
          {'kind':'model','need_id':'models','reason':'Use distinct APIs','count':3,'distinct_models':True}}
    with pytest.raises(FrameworkError,match='available catalogue'):
        external_gaps([need],catalogue)
    bad=deepcopy(need);bad['resource']['kind']='material'
    with pytest.raises(ValidationError):external_gaps([bad],catalogue)
    compute={'capability':'compute_host','blocking_action':'run_preflight','resource':
             {'kind':'compute','need_id':'host','reason':'Run synthetic checks in an authorized container'}}
    requirements,matched=external_gaps([compute],catalogue)
    assert requirements[0]['kind']=='compute' and not matched['satisfied']
    bad=deepcopy(need);bad.update(capability='access_permission');bad['resource'].update(candidate_ids=['0'],count=2)
    with pytest.raises(FrameworkError):external_gaps([bad],catalogue)


def test_new_start_uses_system_policy_but_original_start_replay_keeps_frozen_policy(research,monkeypatch):
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app,_run_id
    from edara.framework.p1a.db import Database
    from edara.framework.execution.service import RuntimeService
    db,_,_=research;prepare_authority(research)
    cfg=config();seen=[]
    def start(workspace,value,*,idempotency_key):
        seen.append(deepcopy(value));memory=Database(workspace/'research.db')
        try:
            rt=RuntimeService(memory.conn);rt.initialize()
            e=rt.submit({'kind':'policy'},source='human',actor='ui',idempotency_key=idempotency_key,
                        budget_microusd=value['budget_microusd'],config=value)
            return {'execution_id':e['execution_id']}
        finally:memory.close()
    app=create_app([db.path.parent],policy_defaults=cfg)
    monkeypatch.setattr(app.state.policy_workers,'start',start)
    with TestClient(app) as browser:
        url='/api/runs/'+_run_id(db.path.parent)+'/policy-runs/start'
        body={'mode':'fake','budget_microusd':100000,'idempotency_key':'new-preparation'}
        first=browser.post(url,json=body);assert first.status_code==202,first.text
        second=browser.post(url,json=body);assert second.json()==first.json()
        assert all(s['preparation']['responsibility_policy']==POLICY for s in seen)
        legacy=deepcopy(seen[0]);legacy['preparation'].pop('responsibility_policy')
        original=start(db.path.parent,legacy,idempotency_key='legacy-preparation')
        response=browser.post(url,json={**body,'idempotency_key':'legacy-preparation'})
        assert response.status_code==202 and response.json()==original
        assert 'responsibility_policy' not in seen[-1]['preparation']
    assert 'responsibility_policy' not in cfg['preparation']


@pytest.mark.parametrize('keep_plan',[False,True])
def test_policy_designer_review_and_preparation_finish_without_user_authorship(research,monkeypatch,keep_plan):
    db,svc,contract=research
    svc.apply_review_policy(svc.review_policy_preview(policy_version='research-stage/light-plan-v1',author_review_routing='author-review/v1'),
        idempotency_key='system-preparation-light',execution_context={'source':'test','actor':'fixture'})
    experiments,base,mandate=prepare_authority(research,models=True)
    old=deepcopy(svc.get_version(base['version_id']))
    cfg=config(True);cfg['preparation']['responsibility_policy']=POLICY
    backend=ReceiptBackend(db.conn)
    monkeypatch.setattr(ResourceService,'_public_url',staticmethod(lambda url:None))
    gets=[]
    transport=httpx.MockTransport(lambda request:(gets.append(str(request.url)) or httpx.Response(200,content=b'fixed dataset')))
    class Designer(FakeStageClient):
        def response(self,p):
            assert p['experimental_materials']['preparation_responsibility']==POLICY
            assert p['experimental_materials']['design_tasks']
            if keep_plan:
                return {'keep_plan':True,'plan_version_id':p['retain_plan_version'],'reason':'Retain the reviewed scientific definition; correct the implementation instead'}
            value=deepcopy(base['payload']);value.update(objective='Refined prospective design',seeds=[17],mandate_version=p['mandate_version'])
            return _plan_author_output(p, value)
    seen=[]
    def prepare(p):
        assert p['delegated_task']['reason'] and p['delegated_task']['expected_information_or_resolution']
        assert p['responsibility_policy']==POLICY
        seen.append(p)
        if p['plan']['objective']!='Refined prospective design' and not p.get('design_resolutions'):
            return {'action':'needs_design','reason':'Designer should supply the justified design choices',
                    'design_task':{'question':'Fix the prospective design and seed before implementation','required_outputs':['Reviewed design detail'],
                                   **({'proposed_analysis':{**base['payload']['analysis'],'estimand':'An alternative proposed estimand'}} if keep_plan else {})}}
        history=[h for h in p['history'] if h['action'] not in {'needs_design','recover_saved_drafts'}]
        if not history:return {'action':'fetch_file','reason':'Acquire the material in preparation','parameters':{'url':'https://fixture.invalid/data','purpose':'Build the fixed material'}}
        if len(history)==1:return {'action':'prepare_environment','reason':'Build the environment ourselves','parameters':{'image_reference':'fixture:latest','plan_version_id':p['plan_version_id'],
            'files':{'ready.py':'print(1)'},'commands':[['python','ready.py']],'imports':[]}}
        if not any(h['action']=='submit_implementation' for h in history):
            v=implementation(p['plan_version_id'])
            v['environment']={'environment_id':next(h['outcome']['id'] for h in history if h['action']=='prepare_environment')}
            v['files']['preflight.py']='# independent synthetic check'
            v['protocol_mapping']['preflight']='preflight.py'
            v['node_schemas']={'preflight':{'input':{'type':'object'},'output':{'type':'object','required':['ready']}}}
            v['execution_schedule']={'plan_version_id':p['plan_version_id'],
                'slots':[{'slot_id':'measure','node_id':'measure','profile_version':'subject','unit_id':'u1','condition':'observed'}],
                'max_calls_by_profile':{'subject':1}}
            written={h['outcome']['path'] for h in history if h['action']=='put_draft_file'}
            for path,text in v['files'].items():
                if path not in written:return {'action':'put_draft_file','reason':'Persist one unaccepted source file','parameters':{'path':path,'content':text,'expected_version':None}}
            v.pop('files');v.pop('analysis_definition',None)
            v['manifest_id']=next(h['outcome']['manifest_id'] for h in reversed(history) if h['action']=='put_draft_file')
            return {'action':'submit_implementation','reason':'Submit the actual implementation','implementation':v}
        bundle=next(h['outcome']['id'] for h in history if h['action']=='submit_implementation')
        if not any(h['action']=='run_preflight' for h in history):return {'action':'run_preflight','reason':'Generate synthetic results now','parameters':{'implementation_id':bundle,'node_id':'preflight','input':{'fixture':True}}}
        if not any(h['action']=='verify_implementation' for h in history):return {'action':'verify_implementation','reason':'Use the independent verifier','parameters':{'implementation_id':bundle}}
        return {'action':'finish','reason':'Prepare only; await later execution permission','parameters':{'implementation_id':bundle}}

    ref_client=JSONClient(db,{'files':{'reference.py':'# independent'},'entrypoint':'reference.py'})
    ver_client=JSONClient(db,{'verdict':'accepted','reason':'Fixed independent check','findings':[],'coverage':['protocol','analysis','isolation']})
    with execution_scope(db,kind='experiment',config=cfg,budget_microusd=100_000):
        import time
        time.sleep(0.01)
        step1_job=job(db,'prep-step-1')
        first=experiments.implement(
            {'job_id':step1_job,'plan_version_id':base['version_id'],'mandate_version':mandate['mandate_version'],
             'delegated_task':{'reason':'Prepare the reviewed Plan','expected_information_or_resolution':'Verified preparation bundle'},
             'idempotency_key':'prep-1','reason':'Prepare the reviewed Plan'},
            JSONClient(db,prepare),reference_client=ref_client,verifier=ver_client,backend=backend,transport=transport)
        assert first['status']=='needs_design'
        pending_tasks=design_tasks(db.conn,base['version_id'])
        assert len(pending_tasks)==1
        reopen_list=reopening.candidates(db.conn,base['version_id'])
        assert any(c['trigger_kind']=='implementation_finding' for c in reopen_list)
        designer_packet={
            'author_contract_version':'experiment-plan-design/v4',
            'base_version_id':base['version_id'],
            'retain_plan_version':base['version_id'],
            'target':base['payload'],
            'upstream':[svc.get_version(base['payload']['proposal_version_id'])],
            'mandate_version':mandate['mandate_version'],
            'experimental_materials':{
                'target_rq_ids':['rq-1'],
                'preparation_responsibility':POLICY,
                'design_tasks':pending_tasks,
            },
        }
        authored=Designer(db).response(designer_packet)
        res_job=job(db,'prep-design-res')
        if keep_plan:
            assert authored['keep_plan'] is True
            store.put(db.conn,'design_resolutions',base['version_id'],res_job,{
                'disposition':'keep_plan','plan_version_id':base['version_id'],
                'source_job_id':first['source_job_id'],'task_id':first['task_id']})
            target_plan=base
        else:
            updated_payload={**base['payload'],**authored['replacements'],'mandate_version':mandate['mandate_version']}
            target_plan=svc.create_version(VersionRequest(
                artifact_id=base['artifact_id'],kind='experiment_plan',expected_head=base['version_id'],
                topic_contract_version=contract['version_id'],
                dependency_version_ids=tuple(d['version_id'] for d in base['dependencies']),
                payload=updated_payload,idempotency_key='prep-revise-plan',
                reason='Refine the prospective design using declared resources',
                execution_context=ExecutionContext(source='test',actor='designer')))
            qualification=approve(db,svc,target_plan,key='prep-revise-review')
            assert qualification['required_reviewer_count']==qualification['completed_reviewer_count']==1
            store.put(db.conn,'design_resolutions',base['version_id'],res_job,{
                'disposition':'new_plan','plan_version_id':base['version_id'],
                'new_plan_version_id':target_plan['version_id'],
                'source_job_id':first['source_job_id'],'task_id':first['task_id']})
        step2_job=job(db,'prep-step-2')
        second=experiments.implement(
            {'job_id':step2_job,'plan_version_id':target_plan['version_id'],'mandate_version':mandate['mandate_version'],
             'delegated_task':{'reason':'Prepare the reviewed Plan' if keep_plan else 'Finish bounded preparation',
                               'expected_information_or_resolution':'Verified preparation bundle'},
             'idempotency_key':'prep-1' if keep_plan else 'prep-2',
             'reason':'Prepare the reviewed Plan' if keep_plan else 'Finish bounded preparation'},
            JSONClient(db,prepare),reference_client=ref_client,verifier=ver_client,backend=backend,transport=transport)
        assert second['status'] in {'ready','prepared','preparation_ready'}
    from edara.framework.experiments.responsibility import requests as resp_requests
    assert len(gets)==1 and not resp_requests(db.conn)
    assert svc.get_version(base['version_id'])==old
    assert not store.values(db.conn,'commitments')
    assert design_tasks(db.conn,base['version_id'])==[]
