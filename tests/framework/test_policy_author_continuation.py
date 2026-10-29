"""An existing unpublished author slot resumes without another Policy/audit purchase."""
from __future__ import annotations

import json

import pytest

from edara.framework.execution.correction import correction_preview
from edara.framework.execution.output import pending_outputs
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from edara.framework.p1a.db import now
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_authoring import _setup, _loop, _method
from tests.framework.test_research_versions import research


@pytest.mark.parametrize("ending", ["resume", "pause", "changed_dependency", "legacy_checkpoint"])
def test_paused_author_resumes_after_unrelated_evidence_without_rebuying_policy_or_audit(research, monkeypatch, ending):
    db, scientific, _, policy, _ = _setup(research)
    profile = _profile()
    author = LiveModelClient(db, profile, budget_microusd=200_000, phase="p2")
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sent = []
    async def send(prepared, configured):
        request = json.loads(prepared.body["messages"][-1]["content"])
        correction = request.get("protocol") in {"output-correction/v1", "output-correction/v2"}
        packet = json.loads(request["original_request"]["user"]) if correction else request
        result = _method(packet)
        if not correction:
            result["required_evidence"] = ["outside-the-frozen-packet"]
        sent.append({"correction": correction, "request": request, "result": result})
        return _raw(prepared, content=json.dumps(result))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    loop = _loop(db, author, policy)
    if ending == "legacy_checkpoint":
        from tests.framework.test_policy_research_loop import decision_for
        original_choice = policy.choose
        policy.choose = lambda observation: decision_for(observation, "inspect", target="e1")
        assert loop.run()["status"] == "paused" and not sent
        runtime = RuntimeService(db.conn)
        paused = runtime.get_execution(loop.execution_id)
        runtime.control(loop.execution_id, "resume", expected_control_revision=paused["control_revision"],
                        idempotency_key="continue-fixture-actions", reason="Resume after the fixture's explicit user pause.")
        policy.choose = original_choice
        loop = _loop(db, author, policy, run_id=loop.run_id, execution_id=loop.execution_id)
    # Reproduce an old consumer's blocked semantic classification using the
    # actual first R2 response, not an inserted successful outcome.
    with monkeypatch.context() as old_consumer:
        old_consumer.setattr("edara.framework.execution.correction._correctable", lambda *args, **kwargs: False)
        first = loop.run()
    assert first["status"] == "paused" and len(sent) == 1
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' ORDER BY step DESC LIMIT 1", (loop.run_id,)))
    assert step["status"] == "output_waiting"
    call = dict(db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'"))
    raw = dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (call["call_id"],)))
    failures = [dict(item) for item in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (call["call_id"],))]
    assert failures
    admission = dict(db.fetchone("SELECT * FROM policy_science_admissions WHERE job_id=?", (step["action_job_id"],)))
    if ending == "legacy_checkpoint":
        # Historical scheduler data is retained as evidence. It cannot skip the
        # existing author job, impose a window count, or authorize publication.
        legacy = {"next_step": step["step"] + 1, "completed_steps": 0,
                  "output_waiting_steps": 1, "window_id": "historical-window"}
        db.execute("INSERT INTO policy_checkpoints(checkpoint_id,policy_run_id,receipt_json,created_at) VALUES(?,?,?,?)",
                   ("historical-checkpoint", loop.run_id, json.dumps(legacy), now()))
        db.conn.commit()
    original_checkpoints = [dict(item) for item in db.fetchall("SELECT * FROM policy_checkpoints WHERE policy_run_id=?", (loop.run_id,))]
    windows = [dict(row) for row in db.fetchall("SELECT * FROM policy_science_execution_windows")]
    previous_steps = db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE policy_run_id=?", (loop.run_id,))["n"]
    previous_observations, previous_audits = len(policy.observations), len(policy.audited)
    previews = pending_outputs(db.conn)
    current = next(item for item in previews if item["operation_id"] == call["call_id"])
    assert current["status"] == "ready" and current["correction"]["consumer_correctable"] is True
    assert correction_preview(db.conn, call["call_id"])["remaining_attempts"] == 2
    # Only the global material directory grows. The original packet and its
    # explicitly cited evidence do not change.
    db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) "
        "SELECT 'unrelated-evidence',paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at "
        "FROM evidence WHERE evidence_id='e1'")
    db.conn.commit()
    if ending == "changed_dependency":
        db.execute("UPDATE evidence SET claim='The original bound evidence has changed' WHERE evidence_id='e1'")
        db.conn.commit()
    from edara.framework.policy.research_observation import snapshot
    assert snapshot(db.conn, budget_microusd=200_000)["scientific_snapshot_token"] != json.loads(step["observation_json"])["scientific_snapshot_token"]
    runtime = RuntimeService(db.conn)
    old = runtime.get_execution(loop.execution_id)
    runtime.control(loop.execution_id, "resume", expected_control_revision=old["control_revision"],
                    idempotency_key="resume-original-author", reason="Continue only the original author slot.")
    reviews = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    original_complete = PolicyLoop._complete_research_step
    def pause_after_original(self, science, actual_step, decision, result, observation, **kwargs):
        value = original_complete(self, science, actual_step, decision, result, observation, **kwargs)
        if ending == "pause" and self.run_id == loop.run_id and actual_step["step_id"] == step["step_id"]:
            execution = self.runtime.get_execution(self.execution_id)
            self.runtime.control(self.execution_id, "pause", expected_control_revision=execution["control_revision"],
                idempotency_key="pause-after-original-author", reason="Inspect the recovered draft before any new Policy selection.")
        return value
    monkeypatch.setattr(PolicyLoop, "_complete_research_step", pause_after_original)
    result = _loop(db, author, policy, run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert result["status"] == "paused", result
    final = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
    assert final["status"] == ("stale" if ending == "changed_dependency" else "done")
    assert len(sent) == (1 if ending == "changed_dependency" else 2)
    if ending != "changed_dependency":
        assert sent[1]["correction"]
    assert len(policy.observations) == previous_observations and len(policy.audited) == previous_audits
    assert all(final[key] == step[key] for key in ("decision_job_id", "audit_job_id", "action_job_id", "decision_json", "audit_json"))
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (call["call_id"],))) == raw
    assert all(dict(db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (item["processing_id"],))) == item for item in failures)
    assert dict(db.fetchone("SELECT * FROM policy_science_admissions WHERE job_id=?", (step["action_job_id"],))) == admission
    after_call = dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (call["call_id"],)))
    assert all(after_call[key] == call[key] for key in ("request_json", "response_json", "cost_microusd", "held_microusd", "attempt", "job_id"))
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE provider='live'")["n"] == len(sent)
    methods = [item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method"]
    if ending == "changed_dependency":
        assert not methods
    else:
        assert len(methods) == 1 and methods[0]["eligibility"]["qualification"] == "undetermined"
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == reviews
    assert not [item for item in pending_outputs(db.conn) if item.get("action_job_id") == step["action_job_id"]]
    assert [dict(row) for row in db.fetchall("SELECT * FROM policy_science_execution_windows")] == windows
    assert db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE policy_run_id=?", (loop.run_id,))["n"] == previous_steps
    for saved in original_checkpoints:
        assert dict(db.fetchone("SELECT * FROM policy_checkpoints WHERE checkpoint_id=?", (saved["checkpoint_id"],))) == saved
    assert db.fetchone("SELECT COUNT(*) n FROM policy_checkpoints WHERE policy_run_id=?", (loop.run_id,))["n"] == len(original_checkpoints)
    assert runtime.get_execution(loop.execution_id)["desired_control"] == "pause"
