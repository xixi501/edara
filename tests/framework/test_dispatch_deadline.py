import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.dispatch_deadline import validate
from tests.framework.test_control_cost_ceiling import prepare
from tests.framework.test_execution_operations import db, _prepared, _raw


@pytest.mark.parametrize('value', [True, -1, float('nan'), float('inf'), 'tomorrow'])
def test_invalid_deadline(value):
    with pytest.raises(FrameworkError):
        validate({'dispatch_deadline_epoch': value})


def test_deadline_blocks_new_hold_but_preserves_captured_raw(db):
    with execution_scope(db, kind='test', budget_microusd=1000000, config={'dispatch_deadline_epoch': 100}):
        service, _ = prepare(db, 'first')
        service.clock = lambda: 99
        service.claim('first')
        service.capture_raw('first', 1, _raw(_prepared('first')[1]))
        prepare(db, 'other')
        service.clock = lambda: 100
        with pytest.raises(FrameworkError) as error:
            service.claim('other')
        assert error.value.code == 'runtime_paused'
        assert db.fetchone('SELECT count(*) n FROM execution_attempts')['n'] == 1
        assert service.claim('first')['status'] == 'received'
        service.process_saved('first')
