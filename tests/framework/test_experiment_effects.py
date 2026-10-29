from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.effects import EffectService
from edara.framework.p1a.db import Database, now


def job(db, identity="experiment-job"):
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               (identity, "experiment", "experiment_run", "experiment", "running", "{}", now()))
    db.conn.commit()
    return identity


@pytest.fixture
def db(tmp_path):
    value = Database(tmp_path / "research.db")
    yield value
    value.close()


def test_effect_reads_never_create_schema_or_balance():
    conn = sqlite3.connect(":memory:")
    service = EffectService(conn)
    assert service.get("absent") is None
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    conn.close()


def test_nonmodel_effect_uses_r2_hold_and_does_not_repeat_or_rewrite(db):
    service = EffectService(db.conn)
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=100) as execution:
        service.prepare("effect", job_id=job(db), kind="docker", request={"commitment": "c1"}, quote_microusd=80)
        service.claim("effect")
        assert RuntimeService(db.conn).inflight(execution["execution_id"]) == 1
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == 80
        with pytest.raises(FrameworkError, match="confirmed terminal"):
            service.capture("effect", {"status": "running"})
        assert RuntimeService(db.conn).inflight(execution["execution_id"]) == 1
        service.fail_unknown("effect", "lost reply")
        with pytest.raises(FrameworkError, match="never send"):
            service.claim("effect")
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == 80
        service.capture("effect", {"status": "succeeded", "actual": 7}, cost_microusd=60)
        with pytest.raises(FrameworkError, match="cost cannot be rewritten"):
            service.capture("effect", {"status": "succeeded", "actual": 7}, cost_microusd=0)
        service.capture("effect", {"status": "succeeded", "actual": 7}, cost_microusd=60)
        assert RuntimeService(db.conn).budget()["settled_cost_microusd"] == 60
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == 0
        with pytest.raises(FrameworkError, match="cannot be replaced"):
            service.capture("effect", {"status": "succeeded", "actual": 8})
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_capacity_claim_is_atomic_and_unknown_retains_slot(db):
    service = EffectService(db.conn)
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=100):
        for identity in ("a", "b"):
            service.prepare(identity, job_id=job(db, identity), kind="docker", request={"node": identity}, capacity_key="cpu", quote_microusd=10)
        barrier = threading.Barrier(2)
        def claim(identity):
            other = Database(db.path)
            try:
                barrier.wait(5)
                try:
                    return identity, EffectService(other.conn).claim(identity)["status"]
                except FrameworkError as error:
                    return identity, error.code
            finally:
                other.close()
        contexts = [contextvars.copy_context(), contextvars.copy_context()]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(contexts[i].run, claim, identity) for i, identity in enumerate(("a", "b"))]
            results = dict(f.result(10) for f in futures)
        assert sorted(results.values()) == ["granted", "resource_capacity_wait"]
        winner = next(key for key, value in results.items() if value == "granted")
        other = "b" if winner == "a" else "a"
        service.fail_unknown(winner, "not yet observed")
        with pytest.raises(FrameworkError, match="Capacity"):
            service.claim(other)
        service.capture(winner, {"status": "failed"})
        assert service.claim(other)["status"] == "granted"
        service.capture(other, {"status": "succeeded"})


def test_pause_blocks_new_effects_but_saved_terminal_fact_can_settle(db):
    service = EffectService(db.conn)
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=100) as execution:
        service.prepare("one", job_id=job(db), kind="docker", request={"node": "one"}, quote_microusd=50)
        service.claim("one")
        runtime = RuntimeService(db.conn)
        runtime.control(execution["execution_id"], "pause", expected_control_revision=0, idempotency_key="pause")
        with pytest.raises(FrameworkError):
            service.intent("one", "start")
        service.capture("one", {"status": "succeeded"}, cost_microusd=10)
        assert runtime.inflight(execution["execution_id"]) == 0
        assert runtime.budget()["settled_cost_microusd"] == 10
