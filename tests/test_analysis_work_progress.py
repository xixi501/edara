"""Analysis repairs need a changed unresolved obligation, not a new receipt hash."""
from copy import deepcopy
import pytest
from edara.agent import analysis_work_progress as work
from edara.agent.research_work_policy import POLICY,FULL_POLICY,admit
from edara.agent.proposal_composition import PartCapacityUnavailable
from edara.agent import api_analysis as contract


class View:
    def __init__(self):
        from types import SimpleNamespace
        self.artifacts={}
        self.state_ref=SimpleNamespace(run_id='stable-research-lineage')
    def get(self,collection,key):
        assert collection=='research_artifacts'
        return self.artifacts.get(key)


@pytest.fixture(params=[POLICY,FULL_POLICY],ids=['v1','v2'])
def inputs(monkeypatch,request):
    monkeypatch.setattr(work,'effective',lambda view,call:request.param)
    view=View()
    call=dict(invocation_id='first',capability_id='analysis.primary.generate',inputs=dict(
        collection_sha256='a'*64,analysis_plan_sha256='b'*64,revision_feedback_sha256='0'*64))
    from test_api_analysis import native_plan
    view.artifacts['b'*64]=native_plan()
    view.artifacts['a'*64]=dict(responses=[dict(item_id='first',response_sha256='f'*64)])
    return view,call


def failure(view,call,reference,key='loss',reason='value_mismatch'):
    view.artifacts[reference]=dict(schema_version=contract.VERIFICATION_SCHEMA,
        checks=[dict(key=key,passed=False,reason=reason)])
    changed=deepcopy(call);changed['inputs']['revision_feedback_sha256']=reference
    return changed


def test_analysis_first_repair_then_same_unresolved_obligation_stops(inputs):
    view,call=inputs
    first=work.progress(view,call)
    repair=work.progress(view,failure(view,call,'c'*64))
    assert first['work_ids']==repair['work_ids']
    admit(repair,[dict(work_progress=first)])
    repeated=work.progress(view,failure(view,call,'d'*64))
    assert repeated==repair
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(repeated,[dict(work_progress=first),dict(work_progress=repair)])


def test_new_failure_evidence_can_be_investigated_without_resetting_work(inputs):
    view,call=inputs
    previous=work.progress(view,failure(view,call,'c'*64))
    new=work.progress(view,failure(view,call,'d'*64,key='tail_error'))
    assert previous['work_ids']==new['work_ids']
    admit(new,[dict(work_progress=previous)])


def test_changed_plan_and_independent_role_have_distinct_work(inputs):
    view,call=inputs
    first=work.progress(view,call)
    second=deepcopy(call);second['inputs']['analysis_plan_sha256']='e'*64
    view.artifacts['e'*64]=deepcopy(view.artifacts['b'*64])
    view.artifacts['e'*64]['oracle_parameters']['aggregation']='median'
    third=deepcopy(call);third['capability_id']='analysis.independent.generate'
    assert first['work_ids']==work.progress(view,second)['work_ids']
    assert first['work_bindings']!=work.progress(view,second)['work_bindings']
    assert first['work_ids']!=work.progress(view,third)['work_ids']
    admit(work.progress(view,second),[dict(work_progress=first)])


def test_reworded_code_review_and_new_receipt_are_not_progress(inputs):
    view,call=inputs
    old=deepcopy(call);old['inputs']['revision_feedback_sha256']='c'*64
    new=deepcopy(call);new['inputs']['revision_feedback_sha256']='d'*64
    for key,text in [('c'*64,'wrong loop'),('d'*64,'same issue, new phrasing')]:
        view.artifacts[key]=dict(schema_version=contract.CODE_REVIEW_SCHEMA,issues=[text])
    assert work.progress(view,old)==work.progress(view,new)


def test_wording_plan_hash_collection_metadata_and_tolerance_changes_are_not_progress(inputs):
    view,call=inputs
    previous=work.progress(view,call)
    changed=deepcopy(call)
    changed['inputs'].update(analysis_plan_sha256='e'*64,collection_sha256='c'*64)
    plan=deepcopy(view.artifacts['b'*64])
    plan['question']='A rephrased question'
    plan['critical_quantities'][0].update(definition='The same mean in other words',absolute_tolerance=1)
    plan['external_validation_cases'][0]['name']='Another case label'
    view.artifacts['e'*64]=plan
    view.artifacts['c'*64]=dict(view.artifacts['a'*64],created_at='changed metadata')
    assert previous==work.progress(view,changed)
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(work.progress(view,changed),[dict(work_progress=previous)])



def test_format_progress_uses_actual_obligation_not_error_wording(inputs):
    view,call=inputs
    initial=work.progress(view,call)
    missing=work.progress(view,call,format_feedback=dict(errors={'source_fields':'Missing code'}))
    empty=work.progress(view,call,format_feedback=dict(errors={'source_content':'Empty code'}))
    syntax=work.progress(view,call,format_feedback=dict(errors={'source_syntax':'Invalid syntax'}))
    assert initial['work_ids']==missing['work_ids']==empty['work_ids']==syntax['work_ids']
    assert initial['work_bindings']==missing['work_bindings']==empty['work_bindings']==syntax['work_bindings']
    attempts=[]
    for value in [initial,missing,empty,syntax]:
        admit(value,attempts)
        attempts.append(dict(work_progress=value))
    reworded=work.progress(view,call,format_feedback=dict(errors={'source_fields':'Another diagnostic'}))
    assert reworded==missing
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(reworded,attempts)


@pytest.mark.parametrize('version,enabled',[('v1',False),('v2',False),('v3',True)])
def test_only_explicit_generation_v3_uses_format_progress(inputs,version,enabled):
    view,call=inputs
    original=view.get
    view.get=lambda collection,key: dict(skill_spec=dict(skill_version=version)) if collection=='skill_invocations' else original(collection,key)
    assert work.format_recovery_enabled(view,call) is enabled
