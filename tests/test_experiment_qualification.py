"""Native collection and independent checking use distinct actual qualifications."""
import pytest
import grouped_experiment_fixture as f
from edara.agent.execution_state import read_skill_executions
from edara.agent.runtime import create_run


def collection_first(view,default):
    for capability in ('proposal.method.design','experiment.code.generate',
            'experiment.implementation.review','experiment.run.local','experiment.measurement.review',
            'experiment.checker.generate','experiment.checker.review'):
        found=next((a for a in view['legal_actions'] if a['capability_id']==capability),None)
        if found:
            return found
    return default


def verification_first(view,default):
    for capability in ('experiment.measurement.review','experiment.checker.generate',
            'experiment.checker.review'):
        found=next((a for a in view['legal_actions'] if a['capability_id']==capability),None)
        if found:
            return found
    return collection_first(view,default)


@pytest.mark.parametrize('checker_first',[False,True])
def test_native_collection_does_not_require_cases_or_checker(tmp_path,checker_first):
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v10'
    choose=verification_first if checker_first else collection_first
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',
            basis_path=basis,ports_builder=f.ports(choose_action=choose)) as task:
        captured=f.advance_until(task,'experiment.run.local')
        executions=read_skill_executions(task.store.view())
        collection=task.store.view().get('research_artifacts',captured['skill_result']['outputs']['experiment_result_sha256'])
        assert collection['schema_version']=='edara.experiment-result/v4'
        assert collection['collection_status']=='complete'
        assert collection['verification_status']=='pending'
        assert collection['execution_validity']=='unverified'
        if not checker_first:
            assert not any(e['skill_invocation']['capability_id'] in {
                'experiment.measurement.review','experiment.checker.generate'} for e in executions)
        else:
            assert any(e['skill_invocation']['capability_id']=='experiment.checker.review'
                       for e in executions)
        f.advance_until(task,'experiment.result.verify')
        executions=read_skill_executions(task.store.view())
        assert sum(e['skill_invocation']['capability_id']=='experiment.run.local' for e in executions)==1
        verification=next(e for e in reversed(executions) if e['skill_invocation']['capability_id']=='experiment.result.verify')
        checked=task.store.view().get('research_artifacts',verification['skill_result']['outputs']['experiment_result_sha256'])
        assert checked['verification_status']=='consistent'
        assert checked['raw_artifacts']==collection['raw_artifacts']
        f.advance_until(task,'experiment.result.review')
        assert task.store.verify()['verdict']=='passed'


@pytest.mark.parametrize('status',['pending','mismatch','checker_failed','input_invalid'])
@pytest.mark.parametrize('verdict',['supports','fails'])
def test_unverified_collection_cannot_become_a_scientific_conclusion(status,verdict):
    from edara.errors import ArtifactValidationError
    from edara.agent.experiment_review_context import validate_result_review_payload
    with pytest.raises(ArtifactValidationError,match='Unresolved key calculations'):
        validate_result_review_payload(dict(verdict=verdict,findings=['Measured change.'],limitations=[]),
            execution_validity='unverified',verification_status=status)


def test_native_checker_program_repair_reuses_collected_data(tmp_path):
    config,topic,basis=f.config_and_inputs(tmp_path)
    config['schema_version']='edara.agent-runtime-config/v10'
    with create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',
            basis_path=basis,ports_builder=f.ports(choose_action=collection_first,checker_failure_once=True)) as task:
        first=f.advance_until(task,'experiment.result.verify')
        failed=task.store.view().get('research_artifacts',first['skill_result']['outputs']['experiment_result_sha256'])
        assert failed['collection_status']=='complete'
        assert failed['verification_status']=='checker_failed'
        assert failed['execution_validity']=='unverified'
        f.advance_until(task,'experiment.result.review')
        executions=read_skill_executions(task.store.view())
        assert sum(e['skill_invocation']['capability_id']=='experiment.run.local' for e in executions)==1
        verified=[task.store.view().get('research_artifacts',e['skill_result']['outputs']['experiment_result_sha256'])
            for e in executions if e['skill_invocation']['capability_id']=='experiment.result.verify']
        assert len(verified)==2 and verified[-1]['verification_status']=='consistent'
        assert verified[-1]['raw_artifacts']==failed['raw_artifacts']
        assert task.store.verify()['verdict']=='passed'
