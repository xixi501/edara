"""Actual SQLite/Dispatcher loop: eligible -> preparation -> sourced revision -> ready."""
from copy import deepcopy
from collections import Counter
import json
import time

import httpx
import pytest

from edara.framework.policy.loop import PolicyLoop
from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.offers import OfferSelection
from edara.framework.experiments.resources import ResourceService
from edara.framework.research.fake import FakeStageClient,fake_reviewers
from edara.framework.experiments import store
from tests.framework.test_qualified_preparation_routes import setup
from tests.framework.test_preparation_loop import ReceiptBackend
from tests.framework.experiment_fixture import JSONClient,implementation
from tests.framework.test_policy_experiments import plan_author_output
from tests.framework.test_policy_research_loop import ObservingPolicy,run_policy
from tests.framework.test_research_versions import research


@pytest.mark.parametrize('keep_plan',[False,True])
def test_qualified_preparation_finding_reopens_once_then_resumes_without_replanning(research,monkeypatch,keep_plan):
    start=time.monotonic();db,svc,experiments,base,mandate,cfg=setup(research)
    original=deepcopy(svc.get_version(base['version_id']));backend=ReceiptBackend(db.conn)
    monkeypatch.setattr(ResourceService,'_public_url',staticmethod(lambda url:None))
    downloads=[]
    transport=httpx.MockTransport(lambda request:(downloads.append(str(request.url)) or httpx.Response(200,content=b'fixed preparation material')))
    real_snapshot=PolicyLoop._research_snapshot
    def snapshot(loop):
        view=real_snapshot(loop)
        view['technical_pending'].append({'version_id':'historical-unrelated-idea','status':'unavailable',
                                         'required_action':'recover_original_review_operation'})
        return view
    monkeypatch.setattr(PolicyLoop,'_research_snapshot',snapshot)
    original_calls=[];original_task=[]
    class Designer(FakeStageClient):
        def response(self,packet):
            assert packet['reopen_source']['trigger_kind']=='implementation_finding'
            assert packet['reopen_source']['body']['outcome']['status']=='needs_design'
            original_calls.extend(dict(c) for c in db.fetchall('SELECT call_id,response_json,cost_microusd FROM calls ORDER BY rowid'))
            if keep_plan:
                return {'keep_plan':True,'plan_version_id':packet['retain_plan_version'],
                        'reason':'Retain the independently reviewed science and correct only the implementation.'}
            value=deepcopy(packet['target']);value['objective']='An explicitly revised prospective design from a preparation finding'
            value['analysis']['aggregation']='Compute paired differences and average over declared units.'
            return plan_author_output(packet,value)
    author=Designer(db)
    def prepare(packet):
        if packet['plan_version_id']==base['version_id'] and not packet.get('design_resolutions'):
            original_task.append(dict(db.fetchone("SELECT job_id,parent_job_id,execution_id,action_scope_id FROM jobs "
                "WHERE kind='experiment_preparation' AND json_extract(payload,'$.plan_version_id')=? ORDER BY rowid DESC LIMIT 1",(packet['plan_version_id'],))))
            return {'action':'needs_design','reason':'Actual implementation preparation found an ambiguous aggregation definition.',
                    'design_task':{'question':'Specify how the paired values should be aggregated.',
                                   'required_outputs':['A reviewed exact aggregation definition'],
                                   **({'proposed_analysis':{**base['payload']['analysis'],'estimand':'An alternative proposed target'}} if keep_plan else {})}}
        history=[h for h in packet['history'] if h['action']!='needs_design']
        if not history:
            return {'action':'fetch_file','reason':'Acquire declared preparation input.',
                    'parameters':{'url':'https://fixture.invalid/preparation','purpose':'Prepare fixed synthetic material'}}
        if len(history)==1:
            return {'action':'prepare_environment','reason':'Build a reproducible synthetic environment.',
                'parameters':{'image_reference':'fixture:latest','plan_version_id':packet['plan_version_id'],
                              'files':{'ready.py':'print(1)'},'commands':[['python','ready.py']],'imports':[]}}
        if not any(h['action']=='submit_implementation' for h in history):
            value=implementation(packet['plan_version_id'])
            value['environment']={'environment_id':next(h['outcome']['id'] for h in history if h['action']=='prepare_environment')}
            value['files']['preflight.py']='# synthetic precondition'
            value['protocol_mapping']['preflight']='preflight.py'
            value['node_schemas']={'preflight':{'input':{'type':'object'},'output':{'type':'object','required':['ready']}}}
            value['execution_schedule']={'plan_version_id':packet['plan_version_id'],'slots':[{
                'slot_id':'measure','node_id':'measure','profile_version':'subject','unit_id':'u1','condition':'observed'}],
                'max_calls_by_profile':{'subject':1}}
            written={h['outcome']['path'] for h in history if h['action']=='put_draft_file'}
            for path,text in value['files'].items():
                if path not in written:return {'action':'put_draft_file','reason':'Save one unaccepted implementation file.',
                    'parameters':{'path':path,'content':text,'expected_version':None}}
            value.pop('files');value.pop('analysis_definition',None)
            value['manifest_id']=next(h['outcome']['manifest_id'] for h in reversed(history) if h['action']=='put_draft_file')
            return {'action':'submit_implementation','reason':'Submit the frozen implementation manifest.','implementation':value}
        bundle=next(h['outcome']['id'] for h in history if h['action']=='submit_implementation')
        if not any(h['action']=='run_preflight' for h in history):
            return {'action':'run_preflight','reason':'Check synthetic computation using the actual implementation.',
                    'parameters':{'implementation_id':bundle,'node_id':'preflight','input':{'fixture':True}}}
        if not any(h['action']=='verify_implementation' for h in history):
            return {'action':'verify_implementation','reason':'Use the existing independent implementation verifier.',
                    'parameters':{'implementation_id':bundle}}
        return {'action':'finish','reason':'Preparation is complete; no experiment is authorized.','parameters':{'implementation_id':bundle}}
    class Policy(ObservingPolicy):
        def select(self,offers,observation,**kwargs):
            self.observations.append(deepcopy(observation))
            ready=next((o for o in offers if o['action']=='conclude' and o.get('operation')=='preparation_ready' and o['enabled']),None)
            if ready:
                selected=OfferSelection(offer_id=ready['offer_id'],reason='Deliver the actual preparation receipts.',
                    research_task={'scope':'Preparation only, with no experimental result.'})
            else:
                offer=next(o for o in offers if o['action']=='author_artifact' and o.get('operation')=='reopen' and o['enabled'])
                catalog=offer['catalog'];alias=next(k for k,v in catalog.items() if v['kind']=='design_trigger')
                source=next(c for c in observation['plan_reopen_candidates'] if c['trigger_ref']==catalog[alias]['id'])
                selected=OfferSelection(offer_id=offer['offer_id'],reason='Respond to the exact stored preparation finding.',research_task={
                    'problem_refs':[],'evidence_refs':[k for k,v in catalog.items() if v['kind']=='evidence'],
                    'target_rq_refs':[k for k,v in catalog.items() if v['kind']=='rq' and v['id']=='rq-1'],
                    'change':'Make the aggregation definition explicit.','approach':'Use only the actual preparation finding.',
                    'expected_information':'An independently reviewed computable definition.',
                    'reopen_basis':{'target_version':base['version_id'],'trigger_kind':'implementation_finding','trigger_ref':alias,
                                    'affected_fields':['analysis','objective'],'reason':'The stored implementation finding exposes an ambiguity.'}})
                assert source['target_version']==base['version_id']
            self.selections.append(selected)
            return selected
    policy=Policy(lambda _:None);implementer=JSONClient(db,prepare)
    result,dispatcher=run_policy(db,policy,steps=None,policy_config=cfg|{'policy_protocol':'research/offers-v2'},
        experiment_clients={'experiment_plan':author,'implementation':implementer,
            'reference_analyst':JSONClient(db,{'files':{'reference.py':'# independent reference'},'entrypoint':'reference.py'}),
            'implementation_verifier':JSONClient(db,{'verdict':'accepted','reason':'Independent fixed implementation check.',
                'findings':[],'coverage':['protocol','analysis','isolation']})},
        reviewers=fake_reviewers(db),experiment_backend=backend,experiment_transport=transport)
    assert result['status']=='preparation_ready',result
    assert len(policy.selections)==2 and not policy.audited
    assert len(author.requests)==1 and len(downloads)==1
    assert svc.get_version(base['version_id'])==original
    assert not store.values(db.conn,'commitments') and all(r['task_kind']!='experiment' for r in backend.requests)
    steps=[dict(r) for r in db.fetchall('SELECT action,decision_job_id,audit_job_id FROM policy_steps WHERE policy_run_id=? ORDER BY step',(result['run_id'],))]
    preparations=[s for s in steps if s['action']=='implement_experiment']
    assert len(preparations)==2 and all(s['decision_job_id'] is None and s['audit_job_id'] is None for s in preparations)
    tasks=[dict(r) for r in db.fetchall("SELECT job_id,parent_job_id,execution_id,action_scope_id FROM jobs WHERE kind='experiment_preparation'")]
    assert len(tasks)==(1 if keep_plan else 2) and all(t['parent_job_id']==t['execution_id'] for t in tasks)
    assert next(t for t in tasks if t['job_id']==original_task[0]['job_id'])==original_task[0]
    assert [dict(db.fetchone('SELECT call_id,response_json,cost_microusd FROM calls WHERE call_id=?',(c['call_id'],))) for c in original_calls]==original_calls
    if keep_plan:
        from edara.framework.experiments.tasks import verified_design_resume
        continued=dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND json_extract(intent_json,'$.kind')='preparation_resume'",(result['run_id'],)))
        assert verified_design_resume(db.conn,continued,json.loads(continued['decision_json']))
        tampered=deepcopy(continued);intent=json.loads(tampered['intent_json']);intent['resolution_id']='foreign-resolution';tampered['intent_json']=json.dumps(intent)
        with pytest.raises(FrameworkError):verified_design_resume(db.conn,tampered,json.loads(continued['decision_json']))
    assert sum(s['action']=='review_version' for s in steps)==(0 if keep_plan else 1)
    print(json.dumps({'status':result['status'],'elapsed_seconds':time.monotonic()-start,'policy_calls':len(policy.selections),
        'designer_calls':len(author.requests),'implementation_steps':len(implementer.requests),'plan_reviews':0 if keep_plan else 1,'subject_calls':0}))
