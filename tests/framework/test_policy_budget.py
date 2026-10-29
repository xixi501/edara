from __future__ import annotations

from edara.framework.p1a.db import Database
from edara.framework.policy.budget import effective, grant
from tests.framework.legacy_policy_fixture import PolicyLoop
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.policy.entrypoints import start_job
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from tests.framework.test_execution_operations import _prepared
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_ui_server import _workspace


class Script:
    def __init__(self, decisions):
        self.decisions = list(decisions)

    def decide(self, observation, **kwargs):
        return self.decisions.pop(0)

    def audit(self, decision, observation, **kwargs):
        return AuditDecision(verdict="approve", risk="low", reason="fixture")


class QuoteDispatcher:
    def __init__(self, workspace):
        self.workspace = workspace
        self.granted = False

    def dispatch(self, decision):
        db = Database(self.workspace / "research.db")
        try:
            job = start_job(db, kind="fixture_cost", phase="p4b", payload={})
            profile, prepared = _prepared()
            ops = OperationService(db.conn)
            ops.initialize()
            ops.prepare("fixture-" + job, job_id=job, kind="fixture_cost", profile=profile, prepared=prepared,
                        request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
            ops.claim("fixture-" + job)
            self.granted = True
            return {"status": "done"}
        finally:
            db.close()


def test_zero_budget_pauses_without_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    dispatcher = QuoteDispatcher(workspace)
    result = PolicyLoop(workspace, Script([]), dispatcher, mode="fake", budget_microusd=0).run()
    assert result["status"] == "paused_budget"
    assert not dispatcher.granted


def test_action_cap_blocks_quote_before_any_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    _, prepared = _prepared()
    quote = prepared.quote.cost_bound_microusd
    dispatcher = QuoteDispatcher(workspace)
    policy = Script([PolicyDecision(action="dispatch", role="p4b", budget_microusd=quote - 1, reason="fixture")])
    result = PolicyLoop(workspace, policy, dispatcher, mode="fake", budget_microusd=quote * 2,
                        config={"fixture_model_config": _profile().model_dump(mode="json")}).run()
    assert result["status"] == "paused_budget"
    assert not dispatcher.granted
    db = Database(workspace / "research.db")
    try:
        assert RuntimeService(db.conn).budget("run:" + result["execution_id"])["outstanding_hold_microusd"] == 0
    finally:
        db.close()


def test_explicit_run_grant_does_not_reset_topic_authorization(tmp_path):
    workspace = _workspace(tmp_path)
    result = PolicyLoop(workspace, Script([]), QuoteDispatcher(workspace), mode="fake", budget_microusd=0).run()
    db = Database(workspace / "research.db")
    try:
        before = RuntimeService(db.conn).budget()["limit_microusd"]
        grant(workspace, result["run_id"], 1000, actor="test", reason="extend child cap", idempotency_key="grant-once")
        grant(workspace, result["run_id"], 1000, actor="test", reason="extend child cap", idempotency_key="grant-once")
        assert effective(db, result["run_id"]) == 1000
        assert RuntimeService(db.conn).budget()["limit_microusd"] == before
    finally:
        db.close()
