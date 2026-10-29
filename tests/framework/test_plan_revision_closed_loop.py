"""One offline chain from captured malformed author output to preparation_ready."""
from collections import Counter
from copy import deepcopy
import json
import time

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.correction import RAW_REQUEST_PROTOCOL, consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.obligations import require_ready, verified
from edara.framework.experiments.resources import ResourceService
from edara.framework.experiments.responsibility import POLICY
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext, VersionRequest
from edara.framework.research.reviews import Reviewer
from tests.framework.experiment_fixture import JSONClient, implementation
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher, decision_for
from tests.framework.test_preparation_loop import ReceiptBackend, config, prepare_authority
from tests.framework.test_research_versions import research, approve


def test_captured_raw_correction_review_revision_and_preparation_closed_loop(research,monkeypatch):
    started=time.monotonic();db,svc,contract=research
    svc.apply_review_policy(svc.review_policy_preview(policy_version='research-stage/light-plan-v1',
        author_review_routing='author-review/v1'),idempotency_key='closed-loop-light',
        execution_context={'source':'test','actor':'fixture'})
    experiments,original,mandate=prepare_authority(research,models=True)
    obligation={'requirement_id':'mixed-design-and-preparation','text':
        'Define the paired scoring formula, validate it on synthetic inputs, and obtain separate execution authorization.',
        'required_by':'plan_to_execution','source_ref':'fixture-user-scope'}
    base=svc.create_version(VersionRequest(artifact_id=original['artifact_id'],kind='experiment_plan',
        payload={**original['payload'],'mandate_version':mandate['mandate_version']},expected_head=original['version_id'],topic_contract_version=contract['version_id'],
        dependency_version_ids=(original['payload']['proposal_version_id'],),requirements=(obligation,),
        idempotency_key='retain-mixed-obligation',reason='Record the retained fixture obligation',
        execution_context=ExecutionContext(source='test',actor='fixture-author')))
    approve(db,svc,base,overrides={'experimental_design':'partial'});science=PolicyScienceService(db.conn);science.sync_families()
    preserved=deepcopy(svc.get_version(base['version_id']))
    profile=_profile().model_copy(update={'context_window':1_000_000})
    cfg=config(True);cfg.update(plan_revision_routing='review-designer/v1',budget_microusd=20_000_000,
        policy_protocol='research/offers-v2',experiment_plan_model_config=profile.model_dump(mode='json'))
    cfg['preparation']['responsibility_policy']=POLICY
    author=LiveModelClient(db,profile,budget_microusd=20_000_000,phase='author')
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-only')
    def reject_network(*args,**kwargs):raise AssertionError('No real network is permitted')
    monkeypatch.setattr(httpx.HTTPTransport,'handle_request',reject_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport,'handle_async_request',reject_network)
    sent=[];captured={};first_answer={};author_packets=[]
    def corrected_answer(packet):
        return {'base_version_id':packet['base_version_id'],'reason':'Explicitly refine and classify the existing obligation.',
            'replacements':{'objective':'Refined prospective design','resource_requirements':{},
                'requirement_classifications':[{'requirement_id':obligation['requirement_id'],
                    'reason':'Keep all original obligations and separate their actual verification stages.',
                    'parts':[{'verification_stage':'design','quote':'Define the paired scoring formula,'},
                             {'verification_stage':'preparation','quote':' validate it on synthetic inputs,'},
                             {'verification_stage':'execution','quote':' and obtain separate execution authorization.'}]}]}}
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if packet.get('protocol')==RAW_REQUEST_PROTOCOL:
            sent.append('raw_correction')
            assert packet['original_output_kind']=='captured_text'
            origin=packet['origin_operation_id'] if 'origin_operation_id' in packet else db.fetchone(
                "SELECT operation_id FROM execution_processing WHERE error_code='model_json_shape' ORDER BY rowid DESC LIMIT 1")['operation_id']
            operation=OperationService(db.conn).get(origin)
            captured.update(origin=origin,raw=deepcopy(operation['raw']),attempts=deepcopy(operation['attempts']))
            assert packet['source_raw_hash']==operation['raw']['raw_hash']
            answer=first_answer['value']
        else:
            assert packet.get('author_contract_version')=='experiment-plan-design/v4',packet.keys()
            author_packets.append(deepcopy(packet));sent.append('designer')
            if len(author_packets)==1:
                first_answer['value']=corrected_answer(packet)
                # Two omitted object closers cannot enter the unique one-closer interpretation.
                bad=json.dumps(first_answer['value'])[:-2]
                return _raw(prepared,content=bad,model=configured.model)
            assert packet['target']['objective']=='Refined prospective design'
            answer={'base_version_id':packet['base_version_id'],'reason':'Resolve the exact independent scoring finding.',
                    'replacements':{'analysis':{**packet['target']['analysis'],
                        'aggregation':'Sum paired observed-minus-reference outcomes and divide by the fixed unit count.'}}}
        return _raw(prepared,content=json.dumps(answer),model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)

    class IndependentReview(FakeStageClient):
        def response(self,packet):
            result=super().response(packet)
            assert packet['packet']['review_purpose']=='plan_design/v1'
            interpretation=packet['packet']['requirement_interpretations'][0]
            assert interpretation['original_requirement']==obligation
            assert len(interpretation['parts'])==3
            if len(self.requests)==1:
                result['items']['experimental_design']={'verdict':'partial','reason':'The averaging formula is not explicit.',
                    'evidence_ids':[],'required_changes':['Define the paired scoring formula in the analysis.'],
                    'artifact_refs':['packet:/target/payload/analysis/aggregation']}
            return result
    review=IndependentReview(db)
    backend=ReceiptBackend(db.conn);gets=[]
    monkeypatch.setattr(ResourceService,'_public_url',staticmethod(lambda url:None))
    transport=httpx.MockTransport(lambda request:(gets.append(str(request.url)) or httpx.Response(200,content=b'fixed dataset')))
    def prepare(packet):
        history=packet['history'];plan_id=packet['plan_version_id']
        assert packet['task_runtime']=='preparation-task/v2'
        if not history:return {'action':'fetch_file','reason':'Acquire fixed preparation material','parameters':{
            'url':'https://fixture.invalid/data','purpose':'Use the bounded fixture material'}}
        if len(history)==1:return {'action':'prepare_environment','reason':'Build the declared fixture environment','parameters':{
            'image_reference':'fixture:latest','plan_version_id':plan_id,'files':{'ready.py':'print(1)'},
            'commands':[['python','ready.py']],'imports':[]}}
        if not any(h['action']=='submit_implementation' for h in history):
            value=implementation(plan_id);value['environment']={'environment_id':next(h['outcome']['id'] for h in history if h['action']=='prepare_environment')}
            value['files']['preflight.py']='# independent synthetic input check'
            value['protocol_mapping']['preflight']='preflight.py'
            value['node_schemas']={'preflight':{'input':{'type':'object'},'output':{'type':'object','required':['ready']}}}
            value['execution_schedule']={'plan_version_id':plan_id,'slots':[{'slot_id':'measure','node_id':'measure',
                'profile_version':'subject','unit_id':'u1','condition':'observed'}],'max_calls_by_profile':{'subject':1}}
            written={h['outcome']['path'] for h in history if h['action']=='put_draft_file'}
            for path,text in value['files'].items():
                if path not in written:return {'action':'put_draft_file','reason':'Persist an unaccepted task file',
                    'parameters':{'path':path,'content':text,'expected_version':None}}
            value.pop('files');value.pop('analysis_definition',None)
            value['manifest_id']=next(h['outcome']['manifest_id'] for h in reversed(history) if h['action']=='put_draft_file')
            return {'action':'submit_implementation','reason':'Submit the frozen file manifest','implementation':value}
        bundle=next(h['outcome']['id'] for h in history if h['action']=='submit_implementation')
        if not any(h['action']=='run_preflight' for h in history):return {'action':'run_preflight','reason':'Compute actual synthetic proof',
            'parameters':{'implementation_id':bundle,'node_id':'preflight','input':{'fixture':True}}}
        if not any(h['action']=='verify_implementation' for h in history):return {'action':'verify_implementation',
            'reason':'Use the existing independent verifier','parameters':{'implementation_id':bundle}}
        return {'action':'finish','reason':'Preparation only; execution still needs authority','parameters':{'implementation_id':bundle}}
    negative_checks=[]
    def verify(packet):
        assert all(c['passed'] for c in packet['checks'])
        needs=packet['preparation_requirements'];evidence=packet['requirement_evidence']
        assert len(needs)==1 and any(k.startswith('preflight:') for k in evidence)
        missing={'verdict':'accepted','reason':'Missing obligation evidence is not enough','findings':[],
                 'coverage':['protocol','analysis','isolation']}
        assert not verified(missing,packet)
        current=svc.head(base['artifact_id'])
        with pytest.raises(FrameworkError,match='actual stored facts'):
            require_ready(experiments,current,{'technical_review':missing,'requirement_material':{
                'preparation_requirements':needs,'requirement_evidence':evidence}})
        negative_checks.append(True)
        return {**missing,'reason':'The actual synthetic and independent known-answer checks satisfy the declared preparation part.',
            'requirement_results':[{'requirement_id':need['requirement_id'],'verdict':'satisfied',
                'reason':'Original synthetic preflight and independent known-answer receipts support this obligation.',
                'evidence_refs':[next(k for k in evidence if k.startswith('preflight:')),'primary:0','reference:0']} for need in needs]}
    def choose(view):
        plan=next(v for v in view['research']['artifacts'] if v['artifact_id']==base['artifact_id'])
        if plan['version_id']==base['version_id']:
            return decision_for(view,'author_artifact',target=plan,artifact_kind='experiment_plan',
                parent_versions=[base['payload']['proposal_version_id']],parameters={'target_rq_ids':['rq-1']},
                proposed_change='Refine this prospective design and explicitly split the retained obligation')
        assert plan['eligibility']['qualification']=='eligible','Ordinary partial must route to Designer without Policy'
        if any(p['plan_version_id']==plan['version_id'] for p in view['experiments'].get('preparations',[])):
            return decision_for(view,'conclude',target=plan,parameters={'status':'preparation_ready','scope':'Only fixed preparation is complete'})
        return decision_for(view,'implement_experiment',target=plan)
    class Policy(ObservingPolicy):
        def select(self,offers,observation,**kwargs):
            selected=super().select(offers,observation,**kwargs);offer=next(o for o in offers if o['offer_id']==selected.offer_id)
            if offer['action']=='author_artifact':
                refs=offer['catalog'];current={p['problem_id'] for p in observation.get('current_task',{}).get('current_findings',[])}
                selected=selected.model_copy(update={'research_task':{**selected.research_task,
                    'problem_refs':[k for k,v in refs.items() if v['kind']=='problem' and v['id'] in current][:1],
                    'target_rq_refs':[k for k,v in refs.items() if v['kind']=='rq' and v['id']=='rq-1']}})
            return selected
    policy=Policy(choose);implementer=JSONClient(db,prepare);reference=JSONClient(db,{'files':{'reference.py':'# independent'},'entrypoint':'reference.py'});verifier=JSONClient(db,verify)
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',experiment_clients={'experiment_plan':author,'implementation':implementer,
        'reference_analyst':reference,'implementation_verifier':verifier},experiment_backend=backend,experiment_transport=transport,
        reviewers=[Reviewer('independent-plan-reviewer','fixture','fixed-independent-review',review)])
    loop=PolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,audit_model=policy,budget_microusd=20_000_000,config=cfg)
    result=loop.run()
    assert result['status']=='preparation_ready',result
    assert Counter(sent)=={'designer':2,'raw_correction':1}
    assert len(review.requests)==2 and len(policy.selections)==2 and not policy.audited
    assert negative_checks==[True] and len(gets)==1 and not db.fetchone('SELECT 1 FROM policy_science_requests')
    current=svc.head(base['artifact_id']);assert current['requirements']==preserved['requirements']
    assert svc.get_version(base['version_id'])==preserved
    assert current['payload']['analysis']['aggregation'].startswith('Sum paired')
    assert svc.eligibility(current['version_id'])['qualification']=='eligible'
    route=db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' AND decision_job_id IS NULL",(loop.run_id,))
    assert route and route['audit_job_id'] is None
    operation=OperationService(db.conn).get(captured['origin'])
    assert operation['raw']==captured['raw'] and operation['attempts']==captured['attempts']
    assert operation['attempts'][0]['cost_microusd']>0
    proof=consumed_output_receipt(db.conn,captured['origin'])
    assert proof['requires']==['independent_stage_review'] and proof['scientific_content_equal'] is False
    from edara.framework.experiments import store
    ready=store.values(db.conn,'preparations',plan_version_id=current['version_id'])[-1]
    assert ready['execution_authorized'] is False and ready['empirically_validated'] is False
    assert len(ready['verified_preparation_requirements'])==1 and len(ready['execution_requirements'])==1
    assert all(r['task_kind']!='experiment' for r in backend.requests)
    assert not store.values(db.conn,'commitments')
    state=RuntimeService(db.conn).get_execution(loop.execution_id)
    assert state['budget']['unknown_hold_microusd']==state['budget']['outstanding_hold_microusd']==0
    print(json.dumps({'elapsed_seconds':round(time.monotonic()-started,3),'roles':{'policy':len(policy.selections),
        'designer':2,'raw_correction':1,'reviewer':len(review.requests),'implementation':len(implementer.requests),
        'reference':len(reference.requests),'verifier':len(verifier.requests),'subject':0},
        'original_operation_rebought':False,'status':result['status']}))
