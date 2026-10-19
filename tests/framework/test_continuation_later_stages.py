"""The native planner retains exact later-stage facts without granting new acceptance."""
import asyncio
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.storage.workspace import dump
from test_scientific_continuation import facts, inputs_for, pause_after_http_error, planned, stage, successor, switch


def later_stage(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    fixture.repo.pause(False)
    for kind in ("resolve_gap", "review", "synthesize", "candidate"):
        fixture.execute(fixture.dispatch(kind))
    # Close the original reviewed obligation through the actual control graph.
    original = fixture.send
    async def close(prepared, profile):
        if prepared.body.get("tools"):
            return await original(prepared, profile)
        fixture.sent.append(prepared)
        fixture.clock.advance()
        packet = next(json.loads(row["content"]) for row in prepared.body["messages"]
                      if row["role"] == "user" and row.get("content", "").startswith('{"goal"'))
        choice = next(row for row in packet["legal_actions"] if row["action"] == "close_gaps")
        choice = {**choice, "reason": "Close only the original independently reviewed source obligation."}
        body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(choice)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())
    monkeypatch.setattr(live, "send_raw", close)
    with fixture.repo.workspace.connection() as db:
        fixture.last_policy_round = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0]
    asyncio.run(fixture._graph())
    pause_after_http_error(fixture, monkeypatch)
    return fixture, inputs_for(fixture, inputs["target_parser"])


def test_planner_preserves_synthesis_resolved_gap_and_exact_candidate(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    before, sent, budget = facts(fixture.repo), len(fixture.sent), fixture.calls.ledger.summary()
    plan = planned(fixture, inputs)
    assert facts(fixture.repo) == before
    assert len(fixture.sent) == sent and fixture.calls.ledger.summary() == budget
    assert {item["stage"] for item in plan["artifacts"]} >= {"anchor", "gap_resolution"}
    assert all(item["status"] == "retained" for item in plan["artifacts"])
    assert len([item for item in plan["proposals"] if item["stage"] == "candidate"]) == 1
    assert all(item["status"] == "retained" for item in plan["proposals"])
    assert all(item["status"] == "retained" for item in plan["gaps"])
    assert plan["source_state"]["goal"]["subjects"][0]["subject_id"].startswith(fixture.repo.run_id)
    assert any(row["table"] == "proposal_commits" for row in plan["provenance_rows"])
    assert any(row["table"] == "proposal_reads" for row in plan["provenance_rows"])
    assert any(row["table"] == "proposal_dependencies" for row in plan["provenance_rows"])
    # Opting into X41 creates new coverage/review duties, not new scientific
    # facts or retrospective declarations by the old candidate author.
    inputs["target_config"]["scientific_coverage_contract"] = "edara.scientific-coverage/v1"
    for path in ("edara/framework/domain/science.py", "edara/framework/domain/coverage.py"):
        inputs["source_identity"]["old_files"][path] = "0" * 64
        inputs["changes"].append({"path": path, "before_sha256": "0" * 64,
            "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["eligibility"],
            "reason": "Only additive opt-in X41 coverage obligations change; original types and conditions are retained."})
    upgraded = planned(fixture, inputs)
    assert all(item["status"] == "retained" for item in upgraded["artifacts"])
    assert all(item["status"] == "retained" for item in upgraded["proposals"])
    assert len(fixture.sent) == sent and fixture.calls.ledger.summary() == budget


def test_planner_invalidates_only_affected_later_dependencies(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    path = "edara/framework/domain/science.py"
    inputs["source_identity"]["old_files"][path] = "0" * 64
    inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
        "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["statement"],
        "reason": "This fixture changes statement interpretation while keeping source bytes and atom schema."}]
    plan = planned(fixture, inputs)
    assert all(item["status"] == "retained" for item in plan["documents"])
    assert all(item["status"] == "retained" for item in plan["artifacts"] if item["stage"] == "atom")
    assert all(item["status"] == "invalidated" for item in plan["artifacts"]
               if item["stage"] in {"statement", "relation", "anchor", "gap_resolution"})
    assert all(item["status"] == "invalidated" for item in plan["proposals"] if item["stage"] == "candidate")
    assert all(item["status"] == "invalidated" for item in plan["gaps"])


def test_planner_rejects_candidate_condition_binding_tamper(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    with fixture.repo.workspace.transaction() as db:
        row = db.execute("SELECT * FROM proposal_artifacts WHERE run_id=? AND kind='candidate'",
                         (fixture.repo.run_id,)).fetchone()
        value = json.loads(row["data"])
        value["bound_materials"][0]["original_conditions"] = ["A fabricated condition never read by the author."]
        db.execute("UPDATE proposal_artifacts SET data=? WHERE run_id=? AND artifact_id=?",
                   (dump(value), fixture.repo.run_id, row["artifact_id"]))
    with pytest.raises(FrameworkError, match="conditions and limitations") as rejected:
        planned(fixture, inputs)
    assert rejected.value.code == "corrupt_continuation_state"


def test_unknown_candidate_scope_and_original_hold_are_proven_without_send(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    fixture.repo.pause(False)
    task = fixture.dispatch("candidate")
    async def lost(prepared, profile):
        fixture.sent.append(prepared)
        raise FrameworkError("outcome_unknown", "The fake provider may have received this original candidate request.")
    monkeypatch.setattr(live, "send_raw", lost)
    with pytest.raises(FrameworkError) as failure:
        fixture.execute(task)
    assert failure.value.code == "outcome_unknown"
    fixture.repo.report_failure(task.task_id, failure.value.code, str(failure.value))
    fixture.repo.pause(True)
    before, budget, sent = facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)
    plan = planned(fixture, inputs)
    blocked = next(item for item in plan["unsubmitted_tasks"] if item["task_id"] == task.task_id)
    assert blocked["subject_id"] == task.subject_id and blocked["work_kind"] == "candidate"
    assert blocked["failure_code"] == "outcome_unknown"
    unknown = [item for item in blocked["operation_phases"] if item["phase"] == "outcome_unknown"]
    assert len(unknown) == 1 and unknown[0]["send_count"] == 1 and unknown[0]["hold_microusd"] > 0
    assert any(item["table"] == "scopes" and item["key"]["scope_id"] == task.budget_scope_id
               for item in plan["provenance_rows"])
    assert facts(fixture.repo) == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sent
    with pytest.raises(FrameworkError) as unsafe_handoff:
        successor(fixture, plan)
    assert unsafe_handoff.value.code == "research_predecessor_unavailable"
    # Run 56 is a stopped branch with an exited owner, rather than a paused
    # branch whose active unknown operation could still be sending. Seed that
    # recorded terminal boundary only; the operation, hold and fee stay exact.
    with fixture.repo.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
                   ("The recorded engineering branch ended with an unresolved candidate request.", fixture.repo.run_id))
    plan = planned(fixture, inputs)
    old_run = fixture.repo.run_id
    child = successor(fixture, plan)
    switch(fixture, child)
    pause_after_http_error(fixture, monkeypatch)
    next_plan = planned(fixture, inputs_for(fixture, inputs["target_parser"]))
    inherited = next(item for item in next_plan["unsubmitted_tasks"] if item["original_task_id"] == task.task_id)
    assert inherited["origin_run_id"] == old_run and inherited["subject_id"] == task.subject_id
    assert inherited["operation_phases"] == blocked["operation_phases"]
    assert inherited["operation_refs"] == blocked["operation_refs"]
