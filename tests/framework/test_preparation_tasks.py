"""Stable task, immutable draft and deterministic syntax failure trajectories."""
from copy import deepcopy
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.json_syntax import recover_container_syntax
from edara.framework.experiments.tasks import ensure,get,transition
from edara.framework.experiments.drafts import DraftService
from edara.framework.policy.offers import offers_from_view,independent_output_work
from edara.framework.execution.correction import validate_preparation_output
from edara.framework.experiments.preparation import PreparationStepV3
from edara.framework.experiments.preparation_tools import tool_schemas
from tests.framework.test_research_versions import research
from tests.framework.test_preparation_loop import prepare_authority,config
from tests.framework.test_experiment_effects import job

@pytest.mark.parametrize('content',['{"a":1}}','{"a":[1,2]}]','{"a":{"b":2}'])
def test_unique_closer_explanation_preserves_all_values(content):
    value=recover_container_syntax(content)
    assert json.loads(value['repaired_content'])==value['result']
    assert value['proof']['structural_candidates']==1

@pytest.mark.parametrize('content',['{"a":1} {}','{"a":1} text','{"a":1}}}', '{"a":"unfinished','{"a":1,"a":2}}'])
def test_closer_explanation_never_discards_extra_meaning(content):
    with pytest.raises(FrameworkError):recover_container_syntax(content)

def test_task_reference_does_not_reparent_or_reset_scope_and_draft_replay_is_exact(research):
    db,_,_=research;service,plan,mandate=prepare_authority(research)
    with execution_scope(db,kind='experiment',config=config(),budget_microusd=100000) as e:
        first=job(db,'first-delegation');second=job(db,'second-delegation')
        request={'job_id':first,'plan_version_id':plan['version_id'],'mandate_version':mandate['mandate_version']}
        task=ensure(db.conn,request);before=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task,)))
        assert ensure(db.conn,{**request,'job_id':second})==task
        after=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task,)))
        assert before==after and after['parent_job_id']==e['execution_id']
        scopes=[dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')]
        with job_scope(db,task,reference_existing=True):
            writer=job(db,'writer');writer2=job(db,'writer2')
            d=DraftService(service,task,plan['version_id'])
            with job_scope(db,writer):
                a=d.put(writer,'main.py','print(1)\n',None)
                assert d.put(writer,'main.py','print(1)\n',None)==a # Lost caller receipt.
                with pytest.raises(FrameworkError):d.put(writer,'main.py','print(2)',None)
            with job_scope(db,writer2):
                with pytest.raises(FrameworkError):d.put(writer2,'main.py','print(2)',None)
                b=d.put(writer2,'main.py','print(2)\n',a['file_version'])
                assert d.read(a['file_version'])['text']=='print(1)\n'
                assert d.read(b['file_version'])['text']=='print(2)\n'
                for path in ['../bad','/root.py','C:/bad.py','a\\b.py','a//b.py']:
                    with pytest.raises(FrameworkError):d.put(writer2,path,'x',None)
                with pytest.raises(FrameworkError):DraftService(service,'another-task',plan['version_id']).read(a['file_version'])
                assert service.conn.execute('SELECT COUNT(*) FROM experiment_resources').fetchone()[0]==2
        assert RuntimeService(db.conn).budget('run:'+e['execution_id'])['limit_microusd']==100000
        assert all(s in [dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')] for s in scopes)
        transition(db.conn,task,'running')
        RuntimeService(db.conn).finish(e['execution_id'],'waiting',result={'status':'dispatch_failed','error':'Fixed framework failure'})
        from edara.framework.experiments.tasks import active_view
        projected=next(t for t in active_view(db.conn) if t['task_id']==task)
        assert projected['effective_state']=='waiting' and projected['wait_reason']=='technical'

def test_new_stage_contract_advertises_manifest_not_analysis_copy():
    from edara.framework.experiments.drafts import TOOLS
    p={'protocol':'experiment-preparation/v1','task_runtime':'preparation-task/v2','responsibility_policy':'system-preparation/v1',
       'plan_version_id':'plan','plan':{'protocol':[]},'tool_schemas':tool_schemas()|{k:v.model_json_schema() for k,v in TOOLS.items()}}
    schema=PreparationStepV3.model_json_schema()['$defs']['ImplementationSubmission']['properties']
    assert 'manifest_id' in schema and 'files' not in schema and 'analysis_definition' not in schema
    assert validate_preparation_output({'action':'put_draft_file','reason':'Save generated code','parameters':{'path':'a.py','content':'pass','expected_version':None}},p)['action']=='put_draft_file'

def test_serial_blocked_work_cannot_offer_duplicate_implementation():
    from tests.framework.test_policy_selection_packet import _view
    view=_view();view.update(preparation_responsibility='system-preparation/v1',preparation_task_runtime='preparation-task/v2',
        output_pending=[{'status':'blocked','decision':{'action':'implement_experiment','target_version':'plan'}}])
    assert not independent_output_work(view)


def test_correction_count_survives_file_edits_and_changed_error_names():
    from edara.framework.experiments.preparation import correction_failures
    history=[]
    for number in range(3):
        history.extend([{'action':'run_preflight','outcome':{'status':'failed','code':'changed-'+str(number)}},
                        {'action':'put_draft_file','outcome':{'file_version':str(number)}}])
    assert len(correction_failures(history))==3
    history.append({'action':'needs_design','outcome':{'status':'needs_design'}})
    assert len(correction_failures(history))==3
    history.append({'action':'submit_implementation','decision':{'implementation':{'analysis_definition':{'estimand':'proposed'}}},'outcome':{'status':'failed'}})
    assert len(correction_failures(history))==3
    history.append({'action':'run_preflight','outcome':{'status':'succeeded'}})
    assert correction_failures(history)==[]


def test_saved_drafts_recover_separately_without_model_repurchase(research,monkeypatch):
    from tests.framework.test_plan_only_loop import prepared_proposal,authorize_plan,make_loop
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.experiment_fixture import implementation
    from edara.framework.experiments.service import ExperimentService
    from edara.framework.experiments.preparation import PreparationStepV2
    from edara.framework.experiments.tasks import candidate_outputs,recover_candidates
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.execution.json_syntax import recover_single_closure,recover_container_syntax
    db,svc,science,proposal,_=prepared_proposal(research,monkeypatch)
    authorize_plan(db,svc,science,proposal)
    loop,*_=make_loop(db,monkeypatch);assert loop.run()['status']=='plan_reviewed'
    plan=svc.get_version(db.fetchone("SELECT version_id FROM research_versions WHERE kind='experiment_plan' ORDER BY rowid DESC LIMIT 1")['version_id'])
    with execution_scope(db,kind='experiment_authorize',source='human',config={'mode':'local'}) as local:
        science.authorize_experiments(scope='preparation',expected_plan_version=plan['version_id'],expected_mandate_version=science.mandate()['mandate_version'],
            job_id=local['execution_id'],idempotency_key='draft-recovery-authority',reason='Prepare original saved drafts')
    service=ExperimentService(db.conn);service.initialize();sent=[];outputs=[]
    async def send(prepared,profile):
        sent.append(prepared);return _raw(prepared,content=outputs[len(sent)-1],model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    monkeypatch.setattr('edara.framework.execution.json_syntax.recover_container_syntax',recover_single_closure)
    cfg=config();cfg.update(mode='live',implementation_model_config=_profile().model_dump(mode='json'))
    with execution_scope(db,kind='experiment',config=cfg,budget_microusd=1000000) as execution:
        caller=job(db,'draft-delegation');request={'job_id':caller,'plan_version_id':plan['version_id'],'mandate_version':science.mandate()['mandate_version']}
        task=ensure(db.conn,request);client=LiveModelClient(db,_profile(),budget_microusd=1000000)
        with job_scope(db,task,reference_existing=True):
            for n in range(2):
                child=job(db,'old-step-'+str(n))
                packet={'protocol':'experiment-preparation/v1','responsibility_policy':'system-preparation/v1','plan_version_id':plan['version_id'],
                        'plan':plan['payload'],'tool_schemas':tool_schemas(),'history':[{'old_step':n}]}
                bundle=implementation(plan['version_id']);bundle['analysis_definition']={**plan['payload']['analysis'],'estimand':'A proposed changed estimand'}
                bundle['files']={'main.py':f'print({n})','analysis.py':'pass'}
                value={'action':'submit_implementation','reason':'Propose an implementation with analysis changes','implementation':bundle}
                if n:value['parameters']={'preparation_protocol':'experiment-preparation/v1'}
                outputs.append(json.dumps(value)+('}' if n else ''))
                with job_scope(db,child):
                    with pytest.raises(FrameworkError):
                        raw=service._model({**request,'job_id':child},'implementation',client,packet,call_kind='preparation_step')
                        service._record_implementation({**request,'job_id':child},plan,PreparationStepV2.model_validate(raw).implementation,client,None)
        monkeypatch.setattr('edara.framework.execution.json_syntax.recover_container_syntax',recover_container_syntax)
        before=[dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses')];money=RuntimeService(db.conn).budget()
        preview=candidate_outputs(db.conn,task)
        assert len(preview)==2 and preview[1]['syntax']['operation']=='remove' and preview[1]['contract_error']
        result=recover_candidates(service,task,request)
        assert result['status']=='needs_design' and result['scientific_acceptance'] is False and len(sent)==2
        assert RuntimeService(db.conn).budget()==money
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses')]==before
        assert recover_candidates(service,task,request) is None
        candidates=DraftService(service,task,plan['version_id']).list()['candidates']
        assert len(candidates)==2
        versions=[v['files']['main.py'] for v in candidates.values()]
        assert versions[0]!=versions[1]
        assert {DraftService(service,task,plan['version_id']).read(v)['text'] for v in versions}=={'print(0)','print(1)'}
