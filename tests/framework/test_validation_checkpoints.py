from types import SimpleNamespace
import pytest
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService, RuntimeControlError
from edara.framework.policy.validation_checkpoints import enforce, ready
from tests.framework.test_execution_operations import db  # noqa: F401


def test_checkpoint_is_durable_pause_and_only_native_resume_acknowledges_it(db):
    config = {'validation_checkpoints': {'protocol': 'research-validation/v1', 'phases': ['startup_audited']}}
    with execution_scope(db, kind='fixture', budget_microusd=1000, config=config) as execution:
        loop = SimpleNamespace(config=config, db=db, runtime=RuntimeService(db.conn),
                               execution_id=execution['execution_id'])
        view = {'research': {'topic_contract': {'version_id': 'contract-1'}}}
        with pytest.raises(RuntimeControlError):
            enforce(loop, view)
        paused = loop.runtime.get_execution(loop.execution_id)
        assert paused['desired_control'] == 'pause'
        with pytest.raises(RuntimeControlError):
            enforce(loop, view)
        assert loop.runtime.get_execution(loop.execution_id)['control_revision'] == paused['control_revision']
        loop.runtime.control(loop.execution_id, 'resume', expected_control_revision=paused['control_revision'],
            idempotency_key='reviewed-checkpoint', reason='Validation materials inspected')
        enforce(loop, view)
        assert db.fetchone("SELECT count(*) n FROM execution_commands WHERE kind='validation_checkpoint'")['n'] == 1


def test_diagnostic_review_can_trigger_checkpoint_but_incomplete_review_cannot():
    view = {'idea_portfolio': {'comparison_performed': True}, 'research': {'artifacts': [
        {'kind': 'idea', 'version_id': 'idea-1', 'eligibility': {'review_completed': False}},
        {'kind': 'experiment_plan', 'version_id': 'plan-1', 'eligibility': {'review_completed': True,
            'qualification': 'ineligible'}}]}}
    assert ready(view, ['first_idea_reviewed', 'final_plan_reviewed']) == [('final_plan_reviewed', 'plan-1')]


def test_first_method_checkpoint_requires_a_selected_route():
    view = {'idea_portfolio': {'selected_candidate_valid': False},
            'research': {'artifacts': [{'kind': 'method', 'version_id': 'method-1'}]}}
    assert not ready(view, ['first_method_authored'])
    view['idea_portfolio']['selected_candidate_valid'] = True
    assert ready(view, ['first_method_authored']) == [('first_method_authored', 'method-1')]


def test_first_idea_checkpoint_does_not_recur_for_each_scientific_revision(db):
    config = {'validation_checkpoints': {'protocol': 'research-validation/v1', 'phases': ['first_idea_reviewed']}}
    with execution_scope(db, kind='fixture', budget_microusd=1000, config=config) as execution:
        loop = SimpleNamespace(config=config, db=db, runtime=RuntimeService(db.conn), execution_id=execution['execution_id'])
        view = {'idea_portfolio': {'comparison_performed': True}, 'research': {'artifacts': [
            {'kind': 'idea', 'version_id': 'idea-v1', 'eligibility': {'review_completed': True}}]}}
        with pytest.raises(RuntimeControlError):
            enforce(loop, view)
        paused = loop.runtime.get_execution(loop.execution_id)
        loop.runtime.control(loop.execution_id, 'resume', expected_control_revision=paused['control_revision'],
            idempotency_key='reviewed-first-idea', reason='First independent review inspected')
        view['research']['artifacts'][0]['version_id'] = 'idea-v2'
        enforce(loop, view)
        assert db.fetchone("SELECT count(*) n FROM execution_commands WHERE kind='validation_checkpoint'")['n'] == 1
