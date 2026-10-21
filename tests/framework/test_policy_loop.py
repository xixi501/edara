from __future__ import annotations

import json

from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.policy.observation import build

from tests.framework.test_ui_server import _workspace


class ScriptedPolicy:
    def __init__(self, decisions):
        self.decisions = list(decisions)

    def decide(self, observation, *, repair_error=None, job_id=None):
        return self.decisions.pop(0)

    def audit(self, decision, observation, *, job_id=None):
        return AuditDecision(verdict="approve", risk="low", reason="fixture")


class RecordingDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, decision):
        self.calls.append(decision)
        return {"status": "done", "role": decision.role}


def test_policy_loop_stops_without_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    dispatcher = RecordingDispatcher()
    loop = PolicyLoop(workspace, ScriptedPolicy([PolicyDecision(action="stop", reason="consistent")]),
                      dispatcher, mode="fake", execute=True, max_steps=2)
    result = loop.run()
    assert result["status"] == "done"
    assert dispatcher.calls == []


def test_policy_loop_dispatches_allowed_p4b_and_stops(tmp_path):
    workspace = _workspace(tmp_path)
    dispatcher = RecordingDispatcher()
    policy = ScriptedPolicy([
        PolicyDecision(action="dispatch", role="p4b", budget_microusd=1000, reason="baseline missing"),
        PolicyDecision(action="stop", reason="done"),
    ])
    result = PolicyLoop(workspace, policy, dispatcher, mode="fake", execute=True, max_steps=3).run()
    assert result["status"] == "done"
    assert [item.role for item in dispatcher.calls] == ["p4b"]


def test_policy_loop_rejects_new_version_without_flag(tmp_path):
    workspace = _workspace(tmp_path)
    dispatcher = RecordingDispatcher()
    policy = ScriptedPolicy([PolicyDecision(action="dispatch", role="p3", new_version=True,
                                             budget_microusd=1000, reason="retry")])
    result = PolicyLoop(workspace, policy, dispatcher, mode="fake", execute=True,
                        allow_new_version=False).run()
    assert result["status"] == "invalid_decision"
    assert dispatcher.calls == []


def test_policy_loop_audit_reject_blocks_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    db = Database(workspace / "research.db")
    db.execute("DELETE FROM reviews WHERE target_kind='p3_proposal'")
    db.conn.commit(); db.close()

    class RejectAudit:
        def audit(self, decision, observation, *, job_id=None):
            return AuditDecision(verdict="reject", risk="high", reason="new version blocked")

    dispatcher = RecordingDispatcher()
    policy = ScriptedPolicy([PolicyDecision(action="dispatch", role="p3", new_version=True,
                                             budget_microusd=1000, reason="retry")])
    result = PolicyLoop(workspace, policy, dispatcher, mode="fake", execute=True,
                        allow_new_version=True, audit_model=RejectAudit()).run()
    assert result["status"] == "audit_reject"
    assert dispatcher.calls == []


def test_observation_is_bounded_and_includes_allowed_roles(tmp_path):
    workspace = _workspace(tmp_path)
    observation = build(workspace, budget_microusd=50_000, allow_new_version=False)
    assert observation["state"]["p3_proposal"]
    assert any(item["role"] == "p4b" for item in observation["allowed"])
    assert "proposal" not in observation
    assert observation["observation_sha256"]


def test_policy_loop_pause_and_resume(tmp_path):
    from edara.framework.policy.control import set_status

    workspace = _workspace(tmp_path)

    class PauseDispatcher:
        def __init__(self, run_id):
            self.run_id = run_id
            self.calls = []

        def dispatch(self, decision):
            self.calls.append(decision)
            set_status(workspace, self.run_id, "paused")
            return {"status": "done"}

    loop = PolicyLoop(workspace, ScriptedPolicy([
        PolicyDecision(action="dispatch", role="p4b", budget_microusd=1000, reason="pause fixture")]),
        None, mode="fake", execute=True, max_steps=2)
    loop.dispatcher = PauseDispatcher(loop.run_id)
    first = loop.run()
    assert first["status"] == "paused"
    resumed = PolicyLoop(workspace, ScriptedPolicy([PolicyDecision(action="stop", reason="resumed")]),
                         RecordingDispatcher(), mode="fake", execute=True, max_steps=2,
                         run_id=first["run_id"]).run()
    assert resumed["status"] == "done"


def _seed_reserved(workspace, *, baseline, run_id="policy-crash"):
    from edara.framework.p1a.db import Database
    from edara.framework.policy.db import ensure_schema
    db = Database(workspace / "research.db")
    ensure_schema(db)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
               "budget_microusd,config_sha256,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (run_id, str(workspace), "fake", "fake", "fake", 3, 1000, "0" * 64, "running", "now"))
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,baseline_json,"
               "observation_sha256,action,role,target,decision_json,status,cost_microusd,created_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("pstep-crash", run_id, 0, "0:dispatch:p3:", 1, json.dumps(baseline),
                "0" * 64, "dispatch", "p3", None, "{}", "reserved", 0, "now"))
    db.conn.commit(); db.close()
    return run_id


def test_resume_blocks_unresolved_reserved_step(tmp_path):
    import json
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    db = Database(workspace / "research.db")
    count = db.fetchone("SELECT COUNT(*) n FROM p3_proposals")["n"]
    db.close()
    run_id = _seed_reserved(workspace, baseline={"p3_proposals": count})
    result = PolicyLoop(workspace, ScriptedPolicy([]), RecordingDispatcher(), mode="fake",
                        execute=True, run_id=run_id).run()
    assert result["status"] == "unknown_step"


def test_resume_recovers_step_when_artifact_appeared(tmp_path):
    import json
    from edara.framework.p1a.db import Database
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    count = db.fetchone("SELECT COUNT(*) n FROM p3_proposals")["n"]
    db.close()
    run_id = _seed_reserved(workspace, baseline={"p3_proposals": count - 1})
    result = PolicyLoop(workspace, ScriptedPolicy([PolicyDecision(action="stop", reason="recovered stop")]),
                        RecordingDispatcher(), mode="fake", execute=True, run_id=run_id).run()
    assert result["status"] == "done"


def test_audit_revise_returns_control_to_policy(tmp_path):
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    db = Database(workspace / "research.db")
    db.execute("DELETE FROM reviews WHERE target_kind='p3_proposal'")
    db.conn.commit(); db.close()

    class ReviseAudit:
        def audit(self, decision, observation, *, job_id=None):
            return AuditDecision(verdict="revise", risk="high", reason="choose another candidate")

    policy = ScriptedPolicy([
        PolicyDecision(action="dispatch", role="p3", new_version=True, budget_microusd=1000, reason="first"),
        PolicyDecision(action="stop", reason="audit revise handled"),
    ])
    result = PolicyLoop(workspace, policy, RecordingDispatcher(), mode="fake", execute=True,
                        allow_new_version=True, audit_model=ReviseAudit()).run()
    assert result["status"] == "done"


def test_p4b_negative_requires_a_decision_not_silent_stop(tmp_path):
    workspace = _workspace(tmp_path)

    class NegativeDispatcher:
        def dispatch(self, decision):
            return {"status": "evaluated", "verdict": "provisional_negative", "role": decision.role}

    policy = ScriptedPolicy([PolicyDecision(action="dispatch", role="p4b", budget_microusd=1000,
                                             reason="baseline")])
    result = PolicyLoop(workspace, policy, NegativeDispatcher(), mode="fake", execute=True,
                        max_steps=2).run()
    assert result["status"] == "p4b_negative"
