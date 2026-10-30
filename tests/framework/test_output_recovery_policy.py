"""Output recovery keeps the original scientific opinion and paid operation."""
from __future__ import annotations

from copy import deepcopy
import json
import time

import pytest

from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.audit import COMPILER, compile_audit
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.p1a.client import LiveModelClient
from edara.framework.ui.execution_api import operation_view
from tests.framework.test_policy_audit_empty_recovery import inputs
from tests.framework.test_policy_audit_receipt_continuation import (
    continuation, financial_state, frozen_origin, preview_recovery, run_original,
)
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research


class SavedOutput:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def complete_json(self, *args, **kwargs):
        self.calls += 1
        return deepcopy(self.value)


def test_protocol_echo_is_metadata_and_scientific_conditions_are_unchanged():
    payload, decision, observation = inputs()
    raw = {**payload, "protocol": COMPILER}
    client = SavedOutput(raw)
    model = PolicyModel(client)
    audit = model.audit(decision, observation)
    expected = compile_audit(payload, decision, observation)
    assert audit.model_dump(exclude={"compilation"}) == expected.model_dump(exclude={"compilation"})
    assert audit.compilation["output_processing"]["metadata"] == {"protocol": COMPILER}
    assert model.last_audit_raw == raw and client.calls == 1


def test_conflicting_protocol_echo_blocks_without_a_second_scientific_opinion():
    payload, decision, observation = inputs()
    raw = {**payload, "protocol": "wrong-protocol"}
    model = PolicyModel(SavedOutput(raw))
    with pytest.raises(OutputIssue):
        model.audit(decision, observation)
    assert model.client.calls == 1 and model.last_audit_raw == raw


def test_current_blocked_audit_resumes_the_original_job_and_raw_without_sending(research, monkeypatch):
    db, _, _ = research
    with monkeypatch.context() as historical:
        historical.setattr('edara.framework.execution.output_diagnostics.project_undeclared',
                           lambda value, contract: (value, []))
        historical.setattr('edara.framework.execution.shape_recovery.eligible', lambda contract: False)
        original, step, result, sends, dispatcher, profile = run_original(
            research, monkeypatch, fault="nonempty", automatic=True)
    assert result["status"] == "output_blocked" and dispatcher.dispatched == []
    runtime = RuntimeService(db.conn)
    waiting = runtime.get_execution(original.execution_id)
    assert waiting["status"] == "waiting"
    assert step["status"] == "audit_blocked" and step["audit_raw_json"]
    before = [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")]
    money = financial_state(db)
    operation = db.fetchone("SELECT call_id FROM calls WHERE job_id=?", (step["audit_job_id"],))["call_id"]
    count = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    view = operation_view(db.conn, OperationService(db.conn).get(operation))
    assert view["output_recovery"]["status"] == "ready"
    assert view['output_recovery']['metadata']['unconsumed_fields'][0]['value'] == 'This nonempty note must not be discarded.'
    assert len(view["processing_history"]) == 2 and db.conn.total_changes == count
    db.conn.execute("PRAGMA query_only=OFF")
    runtime.control(original.execution_id, "resume", expected_control_revision=waiting["control_revision"],
                    idempotency_key="resume-original-output", reason="Reprocess the original stored output only.")
    monkeypatch.delenv(profile.credential_env)
    model = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy"))
    auditor = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy_audit"))
    resumed = PolicyLoop(db.path.parent, model, TracingDispatcher(db.path.parent, mode="live"),
                         mode="live", audit_model=auditor, run_id=original.run_id, execution_id=original.execution_id)
    again = resumed.run()
    final = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
    assert again["status"] == "inconclusive"
    assert final["audit_job_id"] == step["audit_job_id"] and final["decision_job_id"] == step["decision_job_id"]
    assert final['status'] == 'done' and len(resumed.dispatcher.dispatched) == 1
    assert sends == ["selection", "audit"] and financial_state(db) == money
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")] == before
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 2


def test_legacy_protocol_echo_uses_explicit_interpretation_and_keeps_terminal_origin(research, monkeypatch):
    db, _, _ = research
    original, step, result, sends, _, profile = run_original(research, monkeypatch, fault="protocol")
    assert result["status"] == "audit_failed"
    before, money = frozen_origin(db, original, step), financial_state(db)
    count = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    preview = preview_recovery(db.conn, step["step_id"])
    assert preview["output_recovery"]["status"] == "ready"
    assert preview["output_recovery"]["metadata"] == {"protocol": COMPILER}
    assert db.conn.total_changes == count
    db.conn.execute("PRAGMA query_only=OFF")
    monkeypatch.delenv(profile.credential_env)
    resumed, dispatcher = continuation(db, original, step, profile)
    assert resumed.run()["status"] == "inconclusive"
    assert len(dispatcher.dispatched) == 1 and sends == ["selection", "audit"]
    assert frozen_origin(db, original, step) == before and financial_state(db) == money
    operation = OperationService(db.conn).get(preview["operation_id"])
    assert "output_contract" not in operation["request"]
    audit = json.loads(db.fetchone("SELECT audit_json FROM policy_steps WHERE policy_run_id=?", (resumed.run_id,))["audit_json"])
    assert audit["compilation"]["output_processing"]["metadata"] == {"protocol": COMPILER}


def test_context_keeps_output_contract_failures_waiting(tmp_path):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.db import Database
    db = Database(tmp_path / "research.db")
    try:
        with pytest.raises(OutputIssue):
            with execution_scope(db, kind="fixture", budget_microusd=0) as execution:
                raise OutputIssue("Saved role output cannot be interpreted", classification="schema")
        state = RuntimeService(db.conn).get_execution(execution["execution_id"])
        assert state["status"] == "waiting"
        assert state["result"]["diagnostics"]["original_error"] == "Saved role output cannot be interpreted"
    finally:
        db.close()


def test_blocked_outputs_with_only_generic_work_do_not_buy_a_policy_decision(research, monkeypatch):
    db, _, _ = research
    class NoDecision:
        def select(self, *args, **kwargs):
            raise AssertionError("Generic search and inspect are not independent recovery work")
    loop = PolicyLoop(db.path.parent, NoDecision(), TracingDispatcher(db.path.parent, mode="fake"),
                      mode="fake")
    pending = {"operation_id": "saved-original", "status": "blocked", "diagnostics": {"classification": "schema"},
               "decision": {"action": "author_artifact", "artifact_kind": "idea"}}
    monkeypatch.setattr(loop, "_research_snapshot", lambda: {
        "output_pending": [pending], "research": {"artifacts": []},
        "mandate": {"active": True, "allowed_actions": ["inspect", "seek_evidence", "request_user_input"]},
        "budget": {"remaining_microusd": 50_000}})
    result = loop.run()
    assert result["status"] == "output_blocked"
    assert RuntimeService(db.conn).get_execution(loop.execution_id)["status"] == "waiting"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM policy_steps")["n"] == 0


@pytest.mark.parametrize("channel", ["http", "cli"])
def test_explicit_output_recovery_is_local_and_does_not_restart_policy(research, monkeypatch, capsys, channel):
    db, _, _ = research
    original, step, _, sends, _, _ = run_original(research, monkeypatch, fault="protocol")
    before, money = frozen_origin(db, original, step), financial_state(db)
    preview = preview_recovery(db.conn, step["step_id"])
    operation = OperationService(db.conn).get(preview["operation_id"])
    if channel == "cli":
        from edara.framework.policy.cli import main
        arguments = ["--workspace", str(db.path.parent), "--operation", operation["operation_id"]]
        assert main(["output-recovery-preview", *arguments]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "ready"
        assert main(["output-recover", *arguments, "--raw-id", operation["raw"]["raw_id"],
                     "--expected-request-hash", operation["request_hash"], "--idempotency-key", "local-output"]) == 0
        execution = json.loads(capsys.readouterr().out)
    else:
        from fastapi.testclient import TestClient
        from edara.framework.ui.server import create_app
        client = TestClient(create_app([db.path.parent]))
        run = client.get("/api/runs").json()["runs"][0]["run_id"]
        prefix = f"/api/runs/{run}"
        response = client.get(prefix + "/operations/" + operation["operation_id"] + "/output-recovery-preview")
        assert response.status_code == 200 and response.json()["status"] == "ready"
        request = {"idempotency_key": "local-output", "actor": "user", "reason": "Interpret the original saved output",
                   "expected_request_hash": operation["request_hash"],
                   "evidence": {"kind": "saved_raw", "raw_id": operation["raw"]["raw_id"]}}
        response = client.post(prefix + "/operations/" + operation["operation_id"] + "/output-recoveries", json=request)
        assert response.status_code == 202, response.text
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            execution = client.get(prefix + "/executions/" + response.json()["execution_id"]).json()
            if execution["status"] not in {"queued", "running"}:
                break
            time.sleep(0.02)
        assert client.post(prefix + "/operations/" + operation["operation_id"] + "/output-recoveries", json=request).json()["execution_id"] == execution["execution_id"]
    assert execution["status"] == "completed", execution
    assert execution["result"]["metadata"] == {"protocol": COMPILER}
    assert sends == ["selection", "audit"]
    assert frozen_origin(db, original, step) == before and financial_state(db) == money
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
