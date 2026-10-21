from __future__ import annotations

from edara.framework.p1a.db import Database, now
from edara.framework.policy.budget import effective, grant
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.models import AuditDecision, PolicyDecision

from tests.framework.test_ui_server import _workspace


class Script:
    def __init__(self, decisions):
        self.decisions = list(decisions)

    def decide(self, observation, *, repair_error=None, job_id=None):
        return self.decisions.pop(0)

    def audit(self, decision, observation, *, job_id=None):
        return AuditDecision(verdict="approve", risk="low", reason="fixture")


class CostDispatcher:
    def __init__(self, workspace, cost):
        self.workspace = workspace
        self.cost = cost

    def dispatch(self, decision):
        db = Database(self.workspace / "research.db")
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,response_sha256,"
                   "phase,attempt,cost_microusd,held_microusd,request_json,response_json,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("call-budget-test", "job-budget", "fixture", "fake", "fake", "0" * 64, "0" * 64,
                    "received", 1, self.cost, 0, "{}", "{}", now(), now()))
        db.conn.commit()
        db.close()
        return {"status": "done"}


def test_zero_budget_pauses_without_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    loop = PolicyLoop(workspace, Script([]), CostDispatcher(workspace, 0), mode="fake",
                      budget_microusd=0, execute=True)
    result = loop.run()
    assert result["status"] == "paused_budget"


def test_action_overrun_is_not_a_total_budget_failure(tmp_path):
    workspace = _workspace(tmp_path)
    policy = Script([PolicyDecision(action="dispatch", role="p4b", budget_microusd=100, reason="fixture"),
                     PolicyDecision(action="stop", reason="done")])
    result = PolicyLoop(workspace, policy, CostDispatcher(workspace, 1000), mode="fake",
                        budget_microusd=10_000, execute=True, max_steps=2).run()
    assert result["status"] == "done"


def test_total_overrun_pauses_and_grant_extends_effective_budget(tmp_path):
    workspace = _workspace(tmp_path)
    policy = Script([PolicyDecision(action="dispatch", role="p4b", budget_microusd=100, reason="fixture")])
    result = PolicyLoop(workspace, policy, CostDispatcher(workspace, 1000), mode="fake",
                        budget_microusd=500, execute=True).run()
    assert result["status"] == "paused_budget"
    db = Database(workspace / "research.db")
    try:
        grant(workspace, result["run_id"], 1000, actor="test", reason="extend")
        assert effective(db, result["run_id"]) >= 1500
    finally:
        db.close()
