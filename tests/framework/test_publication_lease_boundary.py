"""Real SQLite lease and paid-receipt boundaries during scientific publication."""
import json
import sqlite3
import time

import pytest

from edara.framework.execution.context import current_context, execution_scope
from edara.framework.execution.service import RuntimeService
from tests.framework.test_execution_operations import _prepare, _raw
from tests.framework.test_execution_service import database
from tests.framework.test_policy_science import _science, _decision, _job
from tests.framework.test_research_versions import research, idea_request, approve


def test_slow_publication_index_keeps_heartbeat_and_negative_findings(research, monkeypatch):
    db, scientific, contract, science, _ = _science(research)
    version = scientific.create_version(idea_request(contract))
    assert approve(db, scientific, version, overrides={"rq:rq-1": "partial"})["qualification"] != "eligible"
    original = science.research.snapshot
    observer = sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True)
    observer.execute("PRAGMA query_only=ON")
    heartbeats = []

    def slow_snapshot():
        heartbeats.append(observer.execute("SELECT heartbeat_at FROM execution_owner").fetchone()[0])
        # Longer than this execution's entire lease. The old writer transaction
        # prevents renewal; a read snapshot must let the real heartbeat advance.
        time.sleep(1.2)
        heartbeats.append(observer.execute("SELECT heartbeat_at FROM execution_owner").fetchone()[0])
        return original()

    try:
        with execution_scope(db, kind="publication", budget_microusd=100_000,
                             heartbeat_seconds=0.01, lease_seconds=1) as execution:
            with monkeypatch.context() as slow:
                slow.setattr(science.research, "snapshot", slow_snapshot)
                science.sync_families()
            RuntimeService(db.conn).assert_dispatch(execution["execution_id"], current_context(db.conn)["owner_token"])
            assert heartbeats[1] - heartbeats[0] > 1
            family = science.family_for(version["version_id"])
            problems = [dict(r) for r in db.fetchall("SELECT * FROM policy_science_problems WHERE family_id=?", (family,))]
            assert any(json.loads(r["data_json"])["criterion"] == "rq:rq-1" for r in problems)
            science.sync_families()
            assert [dict(r) for r in db.fetchall("SELECT * FROM policy_science_problems WHERE family_id=?", (family,))] == problems
            assert scientific.eligibility(version["version_id"])["qualification"] != "eligible"
    finally:
        observer.close()


def test_interrupted_index_reuses_bindings_and_rebuilds_negative_problems(research, monkeypatch):
    db, scientific, contract, science, _ = _science(research)
    version = scientific.create_version(idea_request(contract))
    approve(db, scientific, version, overrides={"rq:rq-1": "partial"})
    budget_before = RuntimeService(db.conn).budget()
    with monkeypatch.context() as crash:
        def interrupted():
            raise RuntimeError("injected interruption before derived problem read")
        crash.setattr(science.research, "snapshot", interrupted)
        with pytest.raises(RuntimeError, match="injected interruption"):
            science.sync_families()
    bindings = [tuple(r) for r in db.fetchall("SELECT * FROM policy_science_family_bindings")]
    assert science.family_for(version["version_id"])
    science.sync_families()
    assert [tuple(r) for r in db.fetchall("SELECT * FROM policy_science_family_bindings")] == bindings
    family = science.family_for(version["version_id"])
    assert any(json.loads(r["data_json"])["criterion"] == "rq:rq-1" for r in
               db.fetchall("SELECT data_json FROM policy_science_problems WHERE family_id=?", (family,)))
    assert RuntimeService(db.conn).budget() == budget_before
    assert scientific.eligibility(version["version_id"])["qualification"] != "eligible"


def test_outcome_receipt_commits_before_replayable_problem_index(research, monkeypatch):
    db, scientific, contract, science, mandate = _science(research)
    version = scientific.create_version(idea_request(contract))
    science.sync_families()
    decision = _decision(mandate, version, science)
    science.admit(decision, _job(db, "outcome"))
    result = {"status": "done", "version_id": version["version_id"]}
    observer = sqlite3.connect(db.path, timeout=0.1)
    try:
        def interrupted_index():
            assert observer.execute("SELECT COUNT(*) FROM policy_science_outcomes WHERE step_id='outcome'").fetchone()[0] == 1
            observer.execute("BEGIN IMMEDIATE")  # No outer writer can block heartbeat.
            observer.rollback()
            raise RuntimeError("injected post-commit indexing interruption")
        with monkeypatch.context() as crash:
            crash.setattr(science, "sync_families", interrupted_index)
            with pytest.raises(RuntimeError, match="post-commit"):
                science.record_outcome("outcome", decision, result)
        receipt = dict(db.fetchone("SELECT * FROM policy_science_outcomes WHERE step_id='outcome'"))
        science.sync_families()
        assert science.record_outcome("outcome", decision, result)["result"] == result
        assert dict(db.fetchone("SELECT * FROM policy_science_outcomes WHERE step_id='outcome'")) == receipt
    finally:
        observer.close()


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
        tables = ["calls", "execution_attempts", "execution_raw_responses", "execution_settlements"]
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
