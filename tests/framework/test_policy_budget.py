from __future__ import annotations

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.policy.budget import effective, grant
from edara.framework.policy.db import ensure_schema as ensure_policy_schema
from edara.framework.policy.entrypoints import start_job
from tests.framework.test_execution_operations import _prepared, FIXTURE_OUTPUT
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_ui_server import _workspace


def test_zero_budget_pauses_without_dispatch(tmp_path, monkeypatch):
    workspace = _workspace(tmp_path)
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        raise AssertionError("Zero budget must not dispatch")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    db = Database(workspace / "research.db")
    try:
        with execution_scope(db, kind="policy", budget_microusd=0, config={"mode": "live"}):
            job = start_job(db, kind="fixture_cost", phase="p4b", payload={})
            client = LiveModelClient(db, _profile(), budget_microusd=0)
            with pytest.raises(FrameworkError) as err:
                client.complete_json("system", "user", job_id=job, kind="fixture_cost", output_contract=FIXTURE_OUTPUT)
            assert err.value.code == "budget_exceeded"
            assert not sent
    finally:
        db.close()


def test_action_cap_blocks_quote_before_any_dispatch(tmp_path, monkeypatch):
    workspace = _workspace(tmp_path)
    _, prepared = _prepared()
    quote = prepared.quote.cost_bound_microusd
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        raise AssertionError("Action cap must block before dispatch")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    db = Database(workspace / "research.db")
    try:
        with execution_scope(db, kind="policy", budget_microusd=quote - 1, config={"mode": "live"}) as execution:
            job = start_job(db, kind="fixture_cost", phase="p4b", payload={})
            client = LiveModelClient(db, _profile(), budget_microusd=quote * 2)
            with pytest.raises(FrameworkError) as err:
                client.complete_json("system", "user", job_id=job, kind="fixture_cost", output_contract=FIXTURE_OUTPUT)
            assert err.value.code == "budget_exceeded"
            assert not sent
            assert RuntimeService(db.conn).budget("run:" + execution["execution_id"])["outstanding_hold_microusd"] == 0
    finally:
        db.close()


def test_explicit_run_grant_does_not_reset_topic_authorization(tmp_path):
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    try:
        ensure_policy_schema(db)
        runtime = RuntimeService(db.conn)
        runtime.initialize()
        execution = runtime.submit({"kind": "policy"}, idempotency_key="budget-run", budget_microusd=0, config={"mode": "fake"})
        run_id = "policy-run-budget"
        db.execute(
            "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, str(workspace), "fake", "fixture", "fixture", 1, 0, "sha", "paused", now(), execution["execution_id"]),
        )
        db.conn.commit()
        before = runtime.budget()["limit_microusd"]
        grant(workspace, run_id, 1000, actor="test", reason="extend child cap", idempotency_key="grant-once")
        grant(workspace, run_id, 1000, actor="test", reason="extend child cap", idempotency_key="grant-once")
        assert effective(db, run_id) == 1000
        assert runtime.budget()["limit_microusd"] == before
    finally:
        db.close()
