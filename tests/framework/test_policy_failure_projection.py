"""Current-step technical failure projection, without rewriting recovery facts."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context, require_job
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from edara.framework.policy.model import PolicyModel
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research


class PreSendFailure:
    def __init__(self, code):
        self.code, self.jobs = code, []

    def complete_json(self, system, user, *, job_id, kind):
        assert kind == "policy_selection"
        self.jobs.append(job_id)
        raise FrameworkError(self.code, "Complete fixture input cannot fit the configured model capacity")


def run_failure(db, code="context_capacity"):
    client = PreSendFailure(code)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, PolicyModel(client), dispatcher, mode="fake", max_steps=1,
                      budget_microusd=100_000)
    return loop, client, dispatcher, loop.run()


@pytest.mark.parametrize("code", ["context_capacity", "capacity_override", "model_not_ready"])
def test_presend_capacity_failure_finishes_current_decision_job_and_step(research, code):
    db, _, _ = research
    loop, client, dispatcher, result = run_failure(db, code)
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
    # A known failed decision is isolated by the existing task-failure
    # contract. With no independent work, the execution waits for engineering.
    assert result["status"] == "waiting_engineering"
    assert RuntimeService(db.conn).get_execution(loop.execution_id)["status"] == "waiting"
    assert step["status"] == "isolated" and job["status"] == "failed" and job["finished_at"]
    assert step["error"] == job["error"] == result["error"]
    failure = json.loads(step["result_json"])
    assert failure["protocol"] == "task-failure/v1" and failure["code"] == code
    assert failure["phase"] == "decision" and failure["message"] == result["error"]
    assert failure["job_id"] == job["job_id"] and failure["step_id"] == step["step_id"]
    assert failure["category"] == "engineering" and failure["next_action"] == "isolate_and_replan"
    assert failure["side_effects"] == "recorded" and failure["model_rounds_used"] == 0
    assert failure["scientific_acceptance"] is False
    receipt = db.fetchone("SELECT result_json FROM execution_commands WHERE idempotency_key=?",
                          (failure["failure_id"],))
    assert json.loads(receipt["result_json"]) == failure
    assert client.jobs == [job["job_id"]] and not dispatcher.dispatched
    assert step["decision_json"] == "{}" and step["audit_job_id"] is None and step["action_job_id"] is None
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == 0


def test_new_failure_does_not_backfill_an_older_failed_runs_active_step(research):
    db, _, _ = research
    old_loop, _, _, _ = run_failure(db)
    # Reproduce the old code's inconsistent projection in this isolated fixture.
    db.execute("UPDATE policy_steps SET status='deciding',error=NULL,result_json=NULL WHERE policy_run_id=?", (old_loop.run_id,))
    db.conn.commit()
    old_step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (old_loop.run_id,)))
    old_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (old_step["decision_job_id"],)))
    new_loop, _, _, _ = run_failure(db)
    assert dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (old_step["step_id"],))) == old_step
    assert dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (old_job["job_id"],))) == old_job
    assert db.fetchone("SELECT status FROM policy_steps WHERE policy_run_id=?", (new_loop.run_id,))["status"] == "isolated"


def test_unknown_policy_call_keeps_original_operation_hold_and_recovery_identity(research, monkeypatch):
    db, _, _ = research
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    sent = []
    async def lose_response(prepared, configured):
        sent.append(prepared.request_fingerprint)
        raise FrameworkError("outcome_unknown", "Fixture lost the response after sending")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", lose_response)
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, PolicyModel(client), dispatcher, mode="fake", max_steps=1,
        budget_microusd=100_000, config={"fixture_model_config": profile.model_dump(mode="json")})
    result = loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
    operation = OperationService(db.conn).get(client.last_call_id)
    assert result["status"] == "waiting" and step["status"] == "deciding"
    assert job["status"] != "failed" and operation["job_id"] == job["job_id"]
    assert operation["transport_status"] == "outcome_unknown" and operation["raw"] is None
    assert len(operation["attempts"]) == len(sent) == 1
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == operation["attempts"][0]["held_microusd"] > 0
    assert step["result_json"] is None and not dispatcher.dispatched


@pytest.mark.parametrize("action,step_status,root_status", [("pause", "paused", "paused"), ("stop", "cancelled", "stopped")])
def test_policy_control_interruption_keeps_existing_projection_and_never_fakes_failure(research, action, step_status, root_status):
    db, _, _ = research
    class ControlClient:
        def complete_json(self, system, user, *, job_id, kind):
            context = current_context(db.conn)
            RuntimeService(db.conn).control(context["execution_id"], action,
                expected_control_revision=context["control_revision"], idempotency_key="fixture-" + action,
                reason="Explicit fixture control before a send")
            require_job(db.conn, job_id)
            raise AssertionError("The control boundary should have interrupted the decision")
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, PolicyModel(ControlClient()), dispatcher, mode="fake", max_steps=1,
                      budget_microusd=100_000)
    result = loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
    assert result["status"] == root_status and step["status"] == step_status
    assert step["interrupted_status"] == "deciding" and step["result_json"] is None
    assert job["status"] == "blocked" and not dispatcher.dispatched
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
