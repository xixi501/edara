"""Readiness obligations require independent judgments over actual bound facts."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import decode_output, OutputIssue
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments import store
from edara.framework.experiments.obligations import projected, verifier_material, verified, require_ready
from edara.framework.research.models import VersionRequest, ExecutionContext
from tests.framework.experiment_fixture import setup
from tests.framework.test_research_versions import research, approve
from tests.framework.test_experiment_effects import job


def requirement(identity, stage=None, due='plan_to_execution'):
    return {'requirement_id':identity,'text':'Verify the retained obligation '+identity,
            'required_by':due,'source_ref':'fixture:'+identity,
            **({'verification_stage':stage} if stage else {})}


def typed_plan(research, requirements):
    db,svc,contract=research
    experiments,base,proposal,_=setup(research)
    old=deepcopy(base)
    payload=deepcopy(base['payload']);payload.update(design_contract='plan-design/v1',resource_requirements={})
    plan=svc.create_version(VersionRequest(artifact_id='typed-obligations',kind='experiment_plan',
        payload=payload,expected_head=None,topic_contract_version=contract['version_id'],
        dependency_version_ids=(proposal['version_id'],),idempotency_key='typed-obligations',
        reason='Offline typed readiness obligations',requirements=tuple(requirements),
        execution_context=ExecutionContext(source='test',actor='fixture')))
    assert approve(db,svc,plan)['qualification']=='eligible'
    assert svc.get_version(base['version_id'])==old
    return experiments,plan,base


def answer(identity, refs=('smoke',)):
    return {'requirement_id':identity,'verdict':'satisfied','reason':'The actual check supports this requirement.',
            'evidence_refs':list(refs)}


def test_independent_design_review_cannot_replace_preparation_proof(research):
    service,plan,_=typed_plan(research,[requirement('smoke','preparation')])
    assert service.research.eligibility(plan['version_id'])['qualification']=='eligible'
    with pytest.raises(FrameworkError) as error:
        require_ready(service,plan,{'technical_review':{'verdict':'accepted','reason':'Looks correct.'}})
    assert error.value.code=='preparation_requirements_open'


def test_execution_and_future_obligations_do_not_require_running_subjects(research):
    service,plan,legacy=typed_plan(research,[requirement('release','execution'),
        requirement('later','preparation','result_to_synthesis')])
    value=projected(service,plan)
    assert [r['requirement_id'] for r in value['readiness_requirements']]==['release']
    result=require_ready(service,plan,{})
    assert result['verified_preparation_requirements']==[]
    assert [r['requirement_id'] for r in result['execution_requirements']]==['release']
    assert projected(service,legacy) is None and require_ready(service,legacy,{})=={}


def test_old_mixed_due_requirement_stays_unclassified_without_prose_inference(research):
    service,plan,_=typed_plan(research,[requirement('mixed')])
    value=projected(service,plan)
    assert value['unclassified_requirements'][0]['requirement_id']=='mixed'
    with pytest.raises(FrameworkError) as error:require_ready(service,plan,{})
    assert error.value.code=='preparation_requirement_unclassified'


def test_reference_and_duplicate_answers_cannot_claim_completion():
    material={'preparation_requirements':[requirement('one','preparation'),requirement('two','preparation')],
              'requirement_evidence':{'smoke':{'passed':True}}}
    for answers in [[answer('one'),answer('one')], [answer('one'),answer('foreign')],
                    [answer('one'),answer('two',['foreign-effect'])], [answer('one'),answer('two',[])]]:
        assert not verified({'requirement_results':answers},material)
    assert verified({'requirement_results':[answer('one'),answer('two')]},material)


def test_verifier_contract_adds_actual_evidence_fields_only_for_new_obligations():
    old={'plan':{},'checks':[]}
    legacy=contract_for_call('implementation_verifier',json.dumps(old))
    assert 'requirement_results' not in legacy.output_schema['properties']
    packet={**old,'preparation_requirements':[requirement('smoke','preparation')],
            'requirement_evidence':{'smoke':{'passed':True}}}
    current=contract_for_call('implementation_verifier',json.dumps(packet))
    review={'verdict':'accepted','reason':'Check passed.','findings':[], 'coverage':['protocol','analysis','isolation']}
    with pytest.raises(OutputIssue):decode_output(review,current)
    review['requirement_results']=[answer('smoke',['foreign'])]
    with pytest.raises(OutputIssue):decode_output(review,current)
    review['requirement_results']=[answer('smoke')]
    assert decode_output(review,current)['payload']==review


def test_preparation_evidence_requires_original_effect_and_correct_plan_binding(research):
    db,_,_=research
    service,plan,_=typed_plan(research,[requirement('smoke','preparation')])
    impl={'resource_inputs':[],'environment':{},'smoke_input':{},'smoke_expected':{'ready':True},
          'files':{'smoke.py':'print("fixed synthetic check")'}}
    bundle=store.put(db.conn,'implementations',plan['version_id'],plan['job_id'],
        {'implementation':impl,'reference':{},'implementation_hash':store.digest(impl)})
    db.conn.commit()
    checks=[{'check_id':'smoke','kind':'smoke','passed':True,'effect_id':'missing-effect','output':{'ready':True}}]
    with pytest.raises(FrameworkError):verifier_material(service,plan,bundle,checks)
    effects=EffectService(db.conn);effects.initialize()
    with execution_scope(db,kind='experiment',config={'mode':'fake'},budget_microusd=1000) as execution:
        action=job(db,'obligation-effects')
        def capture(identity, plan_id):
            effects.prepare(identity,job_id=action,kind='docker',request={'program':{
                'plan_version_id':plan_id,'implementation_id':bundle['id'],'task_kind':'smoke',
                'input_data':{},'files':impl['files']}})
            effects.claim(identity,job_id=action)
            effects.capture(identity,{'status':'succeeded','output':{'ready':True}},cost_microusd=0)
        capture('foreign-effect','foreign-plan')
        checks[0]['effect_id']='foreign-effect'
        with pytest.raises(FrameworkError):verifier_material(service,plan,bundle,checks)
        capture('correct-effect',plan['version_id'])
        checks[0]['effect_id']='correct-effect'
        material=verifier_material(service,plan,bundle,checks)
        validation={'implementation_id':bundle['id'],'requirement_material':material,'checks':checks,
                    'technical_review':{'requirement_results':[answer('smoke')]}}
        assert require_ready(service,plan,validation)['verified_preparation_requirements']==['smoke']
