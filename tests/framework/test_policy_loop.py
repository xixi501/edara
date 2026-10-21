from __future__ import annotations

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
