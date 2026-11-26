"""Real SQLite lease and paid-receipt boundaries during scientific publication."""
import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from tests.framework.test_execution_operations import _prepare, _raw
from tests.framework.test_execution_service import database


@pytest.mark.parametrize("requested_status", ["completed", "paused", "failed"])
def test_expired_unreplaced_owner_closes_projection_without_changing_paid_receipts(database, requested_status):
    db = database
    with execution_scope(db, kind="publication", budget_microusd=100_000) as execution:
        operations, prepared = _prepare(db)
        operations.claim("op-1")
        operations.capture_raw("op-1", 1, _raw(prepared))
        operations.process_saved("op-1")
        _, second = _prepare(db, "op-2", "job-2", user="billing unknown")
        operations.claim("op-2")
        operations.capture_raw("op-2", 1, _raw(second, usage=False))
        operations.process_saved("op-2")
        runtime = RuntimeService(db.conn)
        budget = runtime.budget()
        assert budget["settled_cost_microusd"] > 0 and budget["unknown_hold_microusd"] > 0
        tables = ["execution_operations", "execution_attempts", "execution_raw_responses", "execution_commands"]
        saved = {t: [tuple(r) for r in db.fetchall("SELECT * FROM " + t + " ORDER BY rowid")] for t in tables}
        db.execute("UPDATE execution_owner SET expires_at=0 WHERE singleton=1")
        db.conn.commit()
        value = runtime.finish(execution["execution_id"], requested_status, result={"scientific_acceptance": True})
        assert value["status"] == "waiting"
        assert value["result"]["error_code"] == "runtime_lease_lost"
        assert value["result"]["scientific_acceptance"] is False
        assert runtime.budget() == budget
        assert {t: [tuple(r) for r in db.fetchall("SELECT * FROM " + t + " ORDER BY rowid")] for t in tables} == saved
    assert runtime.get_execution(execution["execution_id"])["status"] == "waiting"
