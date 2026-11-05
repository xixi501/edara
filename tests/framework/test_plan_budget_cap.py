"""Every Plan request shares the original cap; future authors own no reserve."""
from contextlib import contextmanager
from copy import deepcopy
import socket

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import plan_completion
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.science import PolicyScienceService
from edara.framework.providers.live import prepare_call
from edara.framework.research.policy import PLAN_POLICY
from tests.framework.test_execution_operations import _raw, _proof
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_completion import choose_route, user_close
from tests.framework.test_research_plan_tree import PLAN_CONFIG
from tests.framework.test_research_versions import research


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Budget checks must not call a model or network')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)


def large_profile():
    value = _profile().model_dump(mode='json')
    value.update(context_window=1_000_000, max_output_tokens=393216,
                 capacity_policy='max_available/v2', reasoning_in_output=True,
                 capability_checked_on='2026-11-02', capability_source='https://example.invalid/capabilities',
                 parameters={'thinking':{'type':'enabled'}, 'reasoning_effort':'high', 'temperature':0})
    return ModelProfile.model_validate(value)


@contextmanager
def funded(research, *, goal='plan_delivered', limit=7_000_000, profile=None):
    config = deepcopy(PLAN_CONFIG)
    config.update(policy_guidance_version='goal-context/v6', rubric_policy='stage-rubrics/v7')
    config['research_tree']['completion_target'] = goal
    for key in ('policy_model_config', 'p2_model_config', 'p3_editor_model_config', 'experiment_plan_model_config'):
        config[key] = (profile or large_profile()).model_dump(mode='json')
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY, rubric_policy=config['rubric_policy']),
        idempotency_key='fixture-policy', execution_context={'source':'test', 'actor':'fixture'})
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    with execution_scope(db, kind='policy', config=config, budget_microusd=limit) as execution:
        science.configure_research_tree(config, execution['execution_id'])
        yield db, service, contract, science, execution


def prepare(db, execution, identity, *, kind='policy_decision', profile=None, output=None):
    profile = profile or large_profile()
    job = start_job(db, kind=kind, phase='policy', payload={'fixture_request':identity})
    runtime = RuntimeService(db.conn)
    user = 'Use the available public evidence: ' + identity
    with job_scope(db, job):
        capacity = {'schema_version':'edara.framework-capacity-budget/v1',
            'operation_id':identity, 'run_id':execution['execution_id'], 'task_id':job,
            'campaign_id':'topic', 'available_microusd':runtime.budget()['available_microusd'],
            'task_calls_remaining':None} if profile.capacity_policy else None
        prepared = prepare_call(profile, [SystemMessage(content='Select or improve the authorized design.'),
            HumanMessage(content=user)], [], output_limit=output,
            capacity_budget=capacity)
        operations = OperationService(db.conn)
        operations.initialize()
        operations.prepare(identity, job_id=job, kind='fixture', profile=profile, prepared=prepared,
            request={'system':'Select or improve the authorized design.',
                     'user':user, 'prepared':prepared.model_dump(mode='json')})
    return operations, job, prepared


@pytest.mark.parametrize('goal', ['plan_reviewed', 'plan_delivered'])
def test_first_policy_call_uses_seven_dollar_cap_with_large_profiles(research, goal):
    with funded(research, goal=goal) as (db, _, _, _, execution):
        assert plan_completion.current_chain(db.conn) == {}
        operations, job, prepared = prepare(db, execution, 'first')
        assert prepared.output_limit == 393216
        with job_scope(db, job):
            assert operations.claim('first')['status'] == 'granted'
        budget = RuntimeService(db.conn).budget()
        assert budget['limit_microusd'] == 7_000_000
        assert budget['outstanding_hold_microusd'] == prepared.quote.cost_bound_microusd
        assert budget['available_microusd'] == 7_000_000 - prepared.quote.cost_bound_microusd
        operations.record_failure('first', 1, _proof())


def test_optional_improvement_has_no_missing_author_allocation(research):
    with funded(research) as (db, service, contract, _, execution):
        choose_route(db, service, contract)
        operations, job, prepared = prepare(db, execution, 'improvement')
        with job_scope(db, job):
            assert operations.claim('improvement')['status'] == 'granted'
        assert plan_completion.closing(db.conn) is None
        assert RuntimeService(db.conn).budget()['outstanding_hold_microusd'] == prepared.quote.cost_bound_microusd
        operations.record_failure('improvement', 1, _proof())


@pytest.mark.parametrize('closing', [False, True])
def test_original_cap_blocks_next_request_and_never_releases_unknown(research, closing):
    # Both requests fit individually; their combined actual liabilities do not.
    # Use the original quote path, without hypothetical future author costs.
    profile = _profile()
    messages = [SystemMessage(content='Select or improve the authorized design.'),
                HumanMessage(content='Use the available public evidence: unknown')]
    quote = prepare_call(profile, messages, [], output_limit=4096).quote.cost_bound_microusd
    with funded(research, limit=quote * 2 - 1, profile=profile) as (db, service, contract, science, execution):
        if closing:
            choose_route(db, service, contract)
            user_close(db, science, execution)
        kind = 'policy_author_method' if closing else 'policy_decision'
        operations, first, _ = prepare(db, execution, 'unknown', kind=kind, profile=profile, output=4096)
        _, second, next_prepared = prepare(db, execution, 'blocked', kind=kind, profile=profile, output=4096)
        assert next_prepared.quote.cost_bound_microusd == quote
        with job_scope(db, first):
            assert operations.claim('unknown')['status'] == 'granted'
            operations.record_failure('unknown', 1, FrameworkError('outcome_unknown', 'No transport result'))
            with pytest.raises(FrameworkError) as repeated:
                operations.claim('unknown')
            assert repeated.value.code == 'outcome_unknown'
        before = RuntimeService(db.conn).budget()
        assert before['unknown_hold_microusd'] == quote
        with job_scope(db, second), pytest.raises(FrameworkError) as blocked:
            operations.claim('blocked')
        assert blocked.value.code == 'budget_exceeded'
        assert len(operations.get('unknown')['attempts']) == 1
        assert not operations.get('blocked')['attempts']
        assert RuntimeService(db.conn).budget() == before


def test_failed_output_is_charged_to_same_topic_cap(research):
    with funded(research) as (db, _, _, _, execution):
        operations, job, prepared = prepare(db, execution, 'bad-output')
        with job_scope(db, job):
            operations.claim('bad-output')
            operations.capture_raw('bad-output', 1, _raw(prepared, content='invalid json'))
            with pytest.raises(FrameworkError) as invalid:
                operations.process_saved('bad-output')
            assert invalid.value.code == 'model_json_shape'
        result = operations.get('bad-output')
        budget = RuntimeService(db.conn).budget()
        assert result['billing_status'] == 'settled'
        assert result['processing_status'] == 'invalid'
        assert budget['settled_cost_microusd'] > 0
        assert budget['outstanding_hold_microusd'] == 0
        assert budget['available_microusd'] == 7_000_000 - budget['settled_cost_microusd']
