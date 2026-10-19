"""The new scientific scope executes existing graphs and independent gates.

Reviewer judgments here are deterministic synthetic examples, never claims
that a language model or real research contribution has been scientifically
validated by these tests.
"""
from copy import deepcopy
import asyncio
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible
from edara.framework.storage.contribution_review import require_assessment
from edara.framework.storage.material_coverage import selectable
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.scientific_validation import state as validation_state
from test_continuation_later_stages import later_stage
from test_materials_only_validation import validation_inputs, _new_extraction
from test_scientific_continuation import facts, planned, successor, switch
from test_scientific_coverage_integration import strict_model


CASES = {
    "known_ablation": ("prb-02", "predictions.0", "baseline",
        "The closest source already reports the nominal ablation; the draft has not identified a distinct matched control.",
        "Read the existing ablation protocol and state the exact additional control and information gain."),
    "wrong_method": ("bas-01", "material_uses.0.claim", "mechanism",
        "The draft calls a background pipeline the source author's own method; the competing mechanism remains unexamined.",
        "Read and extract the source's actual method and compare that mechanism at the same task boundary."),
    "unsupported_transfer": ("att-01", "material_uses.0.adaptation", "conditions",
        "The declared transfer uses a different representation without a source-bound interface or applicability argument.",
        "Inspect the interface, training conditions and known transfer limitations before asserting the adaptation premise."),
}


def reviewer_model(monkeypatch, case):
    strict_model(monkeypatch)
    original = ProposalFakeModel._science_worker

    def respond(messages):
        name, value = original(messages)
        if case is None or name != "ProposalDraft" or value.get("kind") != "check_candidate":
            return name, value
        value = deepcopy(value)
        assessment = value["assessment"]
        criterion, location, dimension, reason, remedy = CASES[case]
        assessment["findings"].append({"key": "fixture-" + case,
            "artifact_id": assessment["candidate_id"], "locations": [location], "reason": reason,
            "required_change": remedy, "criterion_id": criterion, "blocking": True, "required_action": "supplement"})
        for rubric in assessment["rubrics"]:
            if rubric["criterion_id"] == criterion:
                rubric.update(rating="major_gap", reason=reason)
        for item in assessment["material_coverage"]["dimensions"]:
            if item["dimension"] == dimension:
                item.update(judgment="gap", reason=reason, needed_fact=remedy, obligation_keys=[])
        return name, value

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(respond))


def source_reviews(fixture):
    while fixture.repo.observe().research[0]["review_pending"]:
        task = fixture.dispatch("review")
        fixture.execute(task)
        assert fixture.repo.receipt(task.task_id).status == "recorded"


def close_reviewed_gap(fixture, monkeypatch):
    async def choose(prepared, profile):
        fixture.sent.append(prepared)
        fixture.clock.advance()
        packet = next(json.loads(row["content"]) for row in prepared.body["messages"]
                      if row["role"] == "user" and row.get("content", "").startswith('{"goal"'))
        action = next(row for row in packet["legal_actions"] if row["action"] == "close_gaps")
        body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps({**action,
                "reason": "Close this independently reviewed source obligation; contribution remains unassessed."})}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())
    with monkeypatch.context() as policy:
        policy.setattr(live, "send_raw", choose)
        with fixture.repo.workspace.connection() as db:
            fixture.last_policy_round = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0]
        asyncio.run(fixture._graph())


@pytest.mark.parametrize("case", [None, *CASES])
def test_new_scope_search_extraction_evidence_and_independent_contribution_review(tmp_path, monkeypatch, case):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original = fixture.repo
    original.pause(False)
    blocked = fixture.dispatch("candidate")

    async def unknown(prepared, profile):
        fixture.sent.append(prepared)
        raise FrameworkError("outcome_unknown", "Original candidate B has no confirmed provider outcome")

    monkeypatch.setattr(live, "send_raw", unknown)
    with pytest.raises(FrameworkError) as lost:
        fixture.execute(blocked)
    assert lost.value.code == "outcome_unknown"
    original.report_failure(blocked.task_id, lost.value.code, str(lost.value))
    with original.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
            ("Offline terminal fixture retaining the unresolved candidate B operation", original.run_id))
    old_state = {key: value for key, value in facts(original).items() if key != "source_work"}
    old_unknown = next(row for row in fixture.calls.rows() if row["task_id"] == blocked.task_id)
    assert old_unknown["phase"] == "outcome_unknown" and old_unknown["reserved_microusd"] > 0
    inputs = validation_inputs(fixture, inputs)
    plan = planned(fixture, inputs)
    child = successor(fixture, plan)
    switch(fixture, child)
    monkeypatch.setattr(live, "send_raw", fixture.send)
    _new_extraction(monkeypatch)
    reviewer_model(monkeypatch, case)
    with child.workspace.connection() as db:
        initial = validation_state(child, db)
        assert not initial["search_completed"]
        assert not child.inspect("artifact") and not child.inspect("review")
        assert not child.inspect("candidate")
        assert child._unknown_subject_operations(db, "method")[0]["subject_id"] == blocked.subject_id
    acquire = fixture.dispatch("acquire")
    fixture.execute(acquire)
    assert child.receipt(acquire.task_id).status == "recorded"
    with child.workspace.connection() as db:
        exploration = validation_state(child, db)
        assert exploration["search_completed"] and exploration["search_proofs"]
        assert {proof["run_id"] for proof in exploration["search_proofs"]} == {child.run_id}
        assert child.package(acquire).validation_scope == exploration["validation_scope"]
    search_rows = [row for row in fixture.calls.rows() if row["run_id"] == child.run_id and row["kind"] == "search"]
    assert search_rows and all(row["phase"] == "received" and row["send_count"] == 1 and row["consumed_by"] for row in search_rows)
    author = fixture.dispatch("extract")
    fixture.execute(author)
    assert child.receipt(author.task_id).status == "recorded"
    source_reviews(fixture)
    resolution = fixture.dispatch("resolve_gap")
    fixture.execute(resolution)
    source_reviews(fixture)
    close_reviewed_gap(fixture, monkeypatch)
    synthesis = fixture.dispatch("synthesize")
    fixture.execute(synthesis)
    assert child.receipt(synthesis.task_id).status == "recorded"
    with child.workspace.connection() as db:
        available = child._unknown_subject_operations(db, "method")
        assert len(available) == 1 and available[0]["subject_id"] == blocked.subject_id
    candidate_task = fixture.dispatch("candidate")
    assert candidate_task.subject_id != blocked.subject_id
    fixture.execute(candidate_task)
    candidate = next(row for row in child.inspect("candidate") if row["task_id"] == candidate_task.task_id)
    reviewer = fixture.dispatch("check_candidate")
    assert reviewer.input_artifact_ids == (candidate["artifact_id"],)
    assert child.package(reviewer).scientific_coverage_contract == "edara.scientific-coverage/v1"
    assert child.package(reviewer).validation_scope == exploration["validation_scope"]

    async def interrupt(boundary, task_id):
        if boundary == "after_worker_result":
            raise RuntimeError("Complete assessment saved before scientific submit")

    with pytest.raises(RuntimeError, match="Complete assessment saved"):
        fixture.execute(reviewer, hook=interrupt)
    assert child.receipt(reviewer.task_id) is None
    rows, budget, sent = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    child = fixture.repo
    fixture.execute(reviewer)
    assert len(fixture.sent) == sent and fixture.calls.ledger.summary() == budget
    assert [{key: value for key, value in row.items() if key != "consumed_by"} for row in fixture.calls.rows()] == [
        {key: value for key, value in row.items() if key != "consumed_by"} for row in rows]
    assessment = next(row for row in child.inspect("proposal") if row["kind"] == "assessment" and row["task_id"] == reviewer.task_id)
    assert assessment["data"]["candidate_id"] == candidate["artifact_id"]
    assert assessment["data"]["material_coverage"]["exploration"]["search_refs"]
    assert all(ref["run_id"] == child.run_id for ref in assessment["data"]["material_coverage"]["exploration"]["search_refs"])
    assert assessment["data"]["claims"] and assessment["data"]["contribution"]["nearest_work"]
    with child.workspace.connection() as db:
        if case is None:
            require_assessment(child, db, assessment, approval=True)
            assert selectable(assessment["data"])
        else:
            finding = next(row for row in assessment["data"]["findings"] if row["key"] == "fixture-" + case)
            assert finding["blocking"] and finding["locations"] == [CASES[case][1]]
            assert not selectable(assessment["data"])
            with pytest.raises(FrameworkError) as insufficient:
                require_assessment(child, db, assessment, approval=True)
            assert insufficient.value.code == "material_coverage"
    actions = child.legal_actions(child.observe())
    assert not any(action["action"] == "select" for action in actions)
    assert not any(item.get("work_kind") == "compare_candidates" for action in actions for item in action.get("assignments", ()))
    assert not any(item.get("subject_id") == blocked.subject_id for action in actions for item in action.get("assignments", ()))
    assert {key: value for key, value in facts(original).items() if key != "source_work"} == old_state
    current_unknown = AsyncCalls(original).ledger.row(old_unknown["operation_id"])
    assert current_unknown["phase"] == "outcome_unknown" and current_unknown["send_count"] == 1
    assert current_unknown["reserved_microusd"] == old_unknown["reserved_microusd"]
    before, budget, sends = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(reviewer)
    assert fixture.calls.rows() == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sends
