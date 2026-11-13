import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.control_cost import usage, validate
from edara.framework.execution.operations import OperationService
from tests.framework.test_execution_operations import db, _job, _prepared, _raw  # noqa: F401


def prepare(db, identity):
    service = OperationService(db.conn)
    service.initialize()
    profile, prepared = _prepared(identity)
    _job(db, identity)
    service.prepare(identity, job_id=identity, kind='policy_selection', profile=profile,
        prepared=prepared, request={'system': 'system', 'user': identity,
            'prepared': prepared.model_dump(mode='json')})
    return service, prepared.quote.cost_bound_microusd


@pytest.mark.parametrize('unknown', [False, True])
def test_native_claim_counts_holds_and_unknown_once_before_reserving(db, unknown):
    quote = _prepared('first')[1].quote.cost_bound_microusd
    policy = {'protocol': 'control-cost/v1', 'limit_microusd': quote * 2 - 1}
    with execution_scope(db, kind='test', budget_microusd=quote * 10, config={'control_cost_policy': policy}):
        service, _ = prepare(db, 'first')
        prepare(db, 'other')
        service.claim('first')
        if unknown:
            service.record_failure('first', 1, FrameworkError('outcome_unknown', 'Response lost after dispatch'))
        money = usage(db.conn)
        assert money['held'] == quote and money['unknown'] == (quote if unknown else 0)
        with pytest.raises(FrameworkError) as caught:
            service.claim('other')
        assert caught.value.code == 'budget_exceeded'
        assert caught.value.diagnostics['boundary'] == 'control-cost/v1'
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n'] == 1
        assert usage(db.conn) == money


@pytest.mark.parametrize('policy', [True, {}, {'protocol': 'control-cost/v1', 'limit_microusd': True},
    {'protocol': 'control-cost/v1', 'limit_microusd': -1}])
def test_invalid_cost_limits_fail_before_freezing(policy):
    with pytest.raises(FrameworkError):
        validate({'control_cost_policy': policy})


def test_settled_attempt_releases_hold_without_resetting_cost(db):
    quote = _prepared('first')[1].quote.cost_bound_microusd
    with execution_scope(db, kind='test', budget_microusd=quote * 10,
        config={'control_cost_policy': {'protocol': 'control-cost/v1', 'limit_microusd': quote * 2}}):
        service, _ = prepare(db, 'first')
        service.claim('first')
        service.capture_raw('first', 1, _raw(_prepared('first')[1]))
        service.process_saved('first')
        money = usage(db.conn)
        assert money['settled'] > 0 and money['held'] == money['unknown'] == 0
        prepare(db, 'other')
        service.claim('other')
        assert usage(db.conn)['settled'] == money['settled']
        assert usage(db.conn)['held'] == quote
