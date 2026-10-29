from __future__ import annotations

import json
import pytest
from edara.framework.domain.contracts import FrameworkError

from tests.framework.legacy_policy_fixture import PolicyLoop
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.policy.observation import build_legacy as build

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


def _unreviewed_proposal(workspace):
    from edara.framework.p1a.db import Database
    from edara.framework.research.service import ResearchService
    db = Database(workspace / "research.db")
    try:
        svc = ResearchService(db.conn)
        proposal = next(item for item in svc.snapshot()["artifacts"] if item["kind"] == "proposal")
        svc.create_version({"artifact_id": proposal["artifact_id"], "kind": "proposal",
            "payload": {**proposal["payload"], "title": "An explicitly unreviewed fixture revision"},
            "expected_head": proposal["version_id"], "topic_contract_version": proposal["topic_contract_version"],
            "dependency_version_ids": [item["version_id"] for item in proposal["dependencies"]],
            "idempotency_key": "fixture-unreviewed-proposal", "reason": "Exercise Policy with a new unreviewed version",
            "execution_context": {"source": "test", "actor": "test-author"}})
    finally:
        db.close()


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
                                             budget_microusd=1000, reason="retry")] * 2)
    result = PolicyLoop(workspace, policy, dispatcher, mode="fake", execute=True,
                        allow_new_version=False).run()
    assert result["status"] == "output_blocked"
    assert dispatcher.calls == []


def test_policy_loop_audit_reject_blocks_dispatch(tmp_path):
    workspace = _workspace(tmp_path)
    _unreviewed_proposal(workspace)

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
    from edara.framework.p1a.db import Database
    from edara.framework.execution.service import RuntimeService
    db = Database(workspace / "research.db")
    interrupted = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0", (first["run_id"],)))
    assert interrupted["status"] == "paused" and interrupted["interrupted_status"] == "running"
    original_jobs = db.fetchone("SELECT COUNT(*) n FROM jobs WHERE execution_id=?", (first["execution_id"],))["n"]
    service = RuntimeService(db.conn)
    execution = service.get_execution(first["execution_id"])
    service.control(first["execution_id"], "resume", expected_control_revision=execution["control_revision"],
                    idempotency_key="test-resume", reason="Explicit fixture resume")
    db.close()
    resumed = PolicyLoop(workspace, ScriptedPolicy([PolicyDecision(action="stop", reason="resumed")]),
                         RecordingDispatcher(), mode="fake", execute=True, max_steps=2,
                         run_id=first["run_id"]).run()
    assert resumed["status"] == "done"
    db = Database(workspace / "research.db")
    try:
        restored = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0", (first["run_id"],)))
        assert restored["status"] == "done" and restored["interrupted_status"] is None
        for key in ("step_id", "observation_json", "decision_json", "audit_json", "decision_job_id", "audit_job_id", "action_job_id"):
            assert restored[key] == interrupted[key]
        # Only the following stop decision creates a job; the interrupted action is reused.
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE execution_id=?", (first["execution_id"],))["n"] == original_jobs + 1
    finally:
        db.close()


@pytest.mark.parametrize("action,run_status,step_status", [("pause", "paused", "paused"), ("stop", "stopped", "cancelled")])
def test_control_after_policy_response_closes_projection_and_keeps_original_operation(tmp_path, monkeypatch, action, run_status, step_status):
    from edara.framework.execution.context import current_context
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.db import Database
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile

    workspace = _workspace(tmp_path)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    loop = PolicyLoop(workspace, None, RecordingDispatcher(), mode="fake", max_steps=1,
                      config={"fixture_model_config": profile.model_dump(mode="json")})
    class Model:
        def __init__(self, db):
            self.client = LiveModelClient(db, profile, budget_microusd=50_000, phase="policy")
        def decide(self, observation, *, repair_error=None, job_id=None):
            from edara.framework.execution.output_contract import OutputContract
            return PolicyDecision.model_validate(self.client.complete_json(
                "Fixture Policy", json.dumps(observation), job_id=job_id, kind="policy",
                output_contract=OutputContract(role="fixture_policy", schema=PolicyDecision.model_json_schema(),
                                               semantic_validator="fixture_policy/v1")))
    loop.policy_model = Model(loop.db)
    sent = []
    async def send(prepared, configured):
        sent.append(prepared.request_fingerprint)
        context = current_context(loop.db.conn)
        RuntimeService(loop.db.conn).control(context["execution_id"], action,
            expected_control_revision=context["control_revision"], idempotency_key="fixture-inflight-" + action)
        return _raw(prepared, content='{"action":"stop","reason":"Fixture completed observation"}')
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    result = loop.run()
    assert result["status"] == run_status and len(sent) == 1
    db = Database(workspace / "research.db")
    try:
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (result["run_id"],)))
        assert step["status"] == step_status and step["interrupted_status"] == "deciding"
        assert step["decision_json"] == "{}"
        job = db.fetchone("SELECT status FROM jobs WHERE job_id=?", (step["decision_job_id"],))
        assert job["status"] == "blocked"
        attempt = db.fetchone("SELECT * FROM execution_attempts WHERE execution_id=?", (result["execution_id"],))
        assert attempt["transport_status"] == "response_captured" and attempt["billing_status"] == "settled"
        assert attempt["cost_microusd"] > 0 and attempt["held_microusd"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='policy_step_interrupted' AND reference=?", (step["step_id"],))["n"] == 1
        if action == "stop":
            with pytest.raises(FrameworkError) as refusal:
                RuntimeService(db.conn).control(result["execution_id"], "resume", expected_control_revision=1,
                                               idempotency_key="cannot-resume-stop")
            assert refusal.value.code == "execution_terminal"
        else:
            RuntimeService(db.conn).control(result["execution_id"], "resume", expected_control_revision=1,
                                           idempotency_key="resume-paused-policy")
    finally:
        db.close()
    if action == "pause":
        resumed = PolicyLoop(workspace, None, RecordingDispatcher(), run_id=result["run_id"])
        resumed.policy_model = Model(resumed.db)
        assert resumed.run()["status"] == "done"
        assert len(sent) == 1
        db = Database(workspace / "research.db")
        try:
            final = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
            assert final["status"] == "done" and final["decision_job_id"] == step["decision_job_id"]
            assert final["observation_json"] == step["observation_json"] and final["attempt"] == 1
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE execution_id=?", (result["execution_id"],))["n"] == 1
        finally:
            db.close()


def test_malformed_decision_waits_without_purchasing_another_decision(tmp_path):
    from edara.framework.p1a.client import ModelOutputError
    from edara.framework.p1a.db import Database
    from edara.framework.execution.service import RuntimeService
    workspace = _workspace(tmp_path)
    class Malformed:
        calls = 0
        def decide(self, *args, **kwargs):
            self.calls += 1
            raise ModelOutputError("Fixture known invalid JSON")
    model = Malformed()
    loop = PolicyLoop(workspace, model, RecordingDispatcher(), mode="fake", max_steps=1)
    result = loop.run()
    assert result["status"] == "output_blocked" and model.calls == 1
    db = Database(workspace / "research.db")
    try:
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (result["run_id"],)))
        assert step["status"] == "decision_blocked" and step["attempt"] == 1
        assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (step["decision_job_id"],))["status"] == "blocked"
        assert RuntimeService(db.conn).get_execution(result["execution_id"])["status"] == "waiting"
        recorded = json.loads(step["result_json"])
        assert recorded["original_error"] == recorded["recovery_error"] == "Fixture known invalid JSON"
        execution = RuntimeService(db.conn).get_execution(result["execution_id"])
        RuntimeService(db.conn).control(result["execution_id"], "resume", expected_control_revision=execution["control_revision"],
                                       idempotency_key="resume-original-malformed-output")
    finally:
        db.close()
    resumed = PolicyLoop(workspace, model, RecordingDispatcher(), run_id=result["run_id"])
    assert resumed.run()["status"] == "output_blocked" and model.calls == 1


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
    with pytest.raises(FrameworkError) as error:
        PolicyLoop(workspace, ScriptedPolicy([]), RecordingDispatcher(), mode="fake", execute=True, run_id=run_id)
    assert error.value.code == "legacy_execution_unbound"


def test_artifact_counts_cannot_authorize_historical_step_recovery(tmp_path):
    import json
    from edara.framework.p1a.db import Database
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    count = db.fetchone("SELECT COUNT(*) n FROM p3_proposals")["n"]
    db.close()
    run_id = _seed_reserved(workspace, baseline={"p3_proposals": count - 1})
    with pytest.raises(FrameworkError) as error:
        PolicyLoop(workspace, ScriptedPolicy([]), RecordingDispatcher(), mode="fake", execute=True, run_id=run_id)
    assert error.value.code == "legacy_execution_unbound"


def test_audit_revise_returns_control_to_policy(tmp_path):
    workspace = _workspace(tmp_path)
    _unreviewed_proposal(workspace)

    class ReviseAudit:
        def audit(self, decision, observation, *, job_id=None):
            return AuditDecision(verdict="revise", risk="high", reason="choose another candidate")

    policy = ScriptedPolicy([
        PolicyDecision(action="dispatch", role="p3", new_version=True, budget_microusd=1000, reason="first"),
        PolicyDecision(action="stop", reason="audit revise handled"),
    ])
    result = PolicyLoop(workspace, policy, RecordingDispatcher(), mode="fake", execute=True,
                        allow_new_version=True, audit_model=ReviseAudit()).run()
    assert result["status"] == "blocked"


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
