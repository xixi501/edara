"""Billed incomplete Reviewer output re-enters the existing same-scope graph."""
import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage import review_corrections
from edara.framework.storage.workspace import dump
from live_candidate_fixture import LiveCandidateFixture


class CompletedReviewFixture(LiveCandidateFixture):
    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.truncated_tasks = set()
        self.negative_tasks = set()

    async def send(self, prepared, profile):
        raw = await super().send(prepared, profile)
        if prepared.body.get("tools") and self.last_worker_reply in {
                (identity, "ProposalDraft") for identity in self.truncated_tasks}:
            value = json.loads(base64.b64decode(raw.body_base64))
            value["choices"] = [{"finish_reason": "length", "message": {
                "role": "assistant", "content": "", "reasoning_content": "PRIVATE_REASONING_ONLY"}}]
            value["usage"]["completion_tokens_details"] = {"reasoning_tokens": 10}
            raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(value).encode()).decode()})
        elif prepared.body.get("tools") and self.last_worker_reply in {
                (identity, "ProposalDraft") for identity in self.negative_tasks}:
            value = json.loads(base64.b64decode(raw.body_base64))
            call = value["choices"][0]["message"]["tool_calls"][0]["function"]
            draft = json.loads(call["arguments"])
            item = draft["assessment"]["conditions"][0]
            item["judgment"] = "contradicted"
            draft["assessment"]["findings"] = [{"key": "negative_fixture_condition",
                "artifact_id": draft["assessment"]["candidate_id"], "locations": ["scope"],
                "reason": "The synthetic independent Reviewer finds this use outside its supported condition.",
                "required_change": "Revise the candidate's applicability scope.", "criterion_id": "dat-01",
                "blocking": True, "judgment_keys": ["condition:" + item["material_key"]]}]
            call["arguments"] = json.dumps(draft)
            raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(value).encode()).decode()})
        return raw

    def fail_review(self):
        task = self.prepare_candidate()
        self.truncated_tasks.add(task.task_id)
        with pytest.raises(FrameworkError) as error:
            self.execute(task)
        assert error.value.code == "model_output_truncated"
        self.repo.report_failure(task.task_id, error.value.code, str(error.value))
        return task


def task_operations(fixture, task):
    return [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]


def feedback(fixture, task):
    with fixture.repo.workspace.connection() as db:
        return review_corrections.original(fixture.repo, db, task.task_id)


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_settlement",
                                      "after_worker_result", "after_science_commit"])
def test_completed_truncation_feedback_decide_submit_and_recovery(tmp_path, monkeypatch, boundary):
    fixture = CompletedReviewFixture(tmp_path, monkeypatch)
    parent = fixture.fail_review()
    old_rows = deepcopy(task_operations(fixture, parent))
    failed = old_rows[-1]
    assert failed["phase"] == "received" and failed["response"] is None
    assert failed["raw_response"] and failed["cost_microusd"] == 140
    assert failed["reserved_microusd"] == 0 and failed["send_count"] == 1
    original = feedback(fixture, parent)
    assert original["original_response"] is None
    assert original["original_raw_response"] and original["original_payload"] == {
        "status": "no_complete_formal_submission", "content": "", "tool_calls": []}
    assert original["delivery_failure"]["reasoning_tokens"] == 10
    assert original["delivery_failure"]["kind"] == "completed_truncation"
    assert "PRIVATE_REASONING_ONLY" not in json.dumps(original)
    assert original["structural_diagnostics"] == []
    sent_before_replay = len(fixture.sent)
    with pytest.raises(FrameworkError) as replayed_failure:
        fixture.execute(parent)
    assert replayed_failure.value.code == "model_output_truncated"
    assert len(fixture.sent) == sent_before_replay and task_operations(fixture, parent) == old_rows
    before_money = fixture.calls.ledger.summary()["spent_microusd"]
    before_ids = {row["operation_id"] for row in fixture.calls.rows()}
    child = fixture.dispatch("check_candidate")  # Actual Policy graph and decide.
    assert child.correction_of == parent.task_id
    assert child.input_artifact_ids == parent.input_artifact_ids
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT parent_id FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()[0] == parent.budget_scope_id
    package = fixture.repo.package(child)
    assert {read.span_id for read in fixture.repo.science_reads(parent.task_id)} <= set(package.required_span_ids)
    assert fixture.repo.science_reads(child.task_id) == ()

    fired = []
    def crash(at, identity):
        if at == boundary and not fired and identity.startswith(child.task_id):
            fired.append((at, identity))
            raise RuntimeError("Interrupted existing correction at " + at)
    fixture.calls.fault = crash
    async def hook(at, identity):
        crash(at, identity)
    if boundary:
        with pytest.raises(RuntimeError):
            fixture.execute(child, hook=hook)
        assert fired
        fixture.reopen()
    else:
        fixture.execute(child)
    fixture.execute(child)  # Native checkpoint recovery or idempotent terminal replay.
    assert fixture.repo.receipt(child.task_id).status == "recorded"
    assert task_operations(fixture, parent) == old_rows
    assert fixture.repo.science_reads(child.task_id)
    with fixture.repo.workspace.connection() as db:
        consumed = {row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE run_id=? AND owner_id=?",
            (fixture.repo.run_id, fixture.repo.receipt(child.task_id).commit_id))}
        expected = {row["operation_id"] for row in task_operations(fixture, child)}
        assert consumed == expected and failed["operation_id"] not in consumed
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'review-correction:%'").fetchone()[0] == 1
    delta = [row for row in fixture.calls.rows() if row["operation_id"] not in before_ids]
    assert all(row["send_count"] == 1 and row["reserved_microusd"] == 0 for row in delta)
    assert fixture.calls.ledger.summary()["spent_microusd"] == before_money + 140 * len(delta)
    old_wire = failed["request"]["prepared_call"]["body"]
    for row in task_operations(fixture, child):
        new_wire = row["request"]["prepared_call"]["body"]
        assert {key: new_wire.get(key) for key in ("model", "max_tokens", "thinking", "reasoning_effort")} == {
            key: old_wire.get(key) for key in ("model", "max_tokens", "thinking", "reasoning_effort")}
    received = fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
    assert next(item for item in received if item["original_task_id"] == parent.task_id)["status"] == "handled"
    rows, sent, money = deepcopy(fixture.calls.rows()), len(fixture.sent), fixture.calls.ledger.summary()
    fixture.reopen()
    fixture.execute(child)
    fixture.replay_policy()
    assert fixture.calls.rows() == rows and len(fixture.sent) == sent and fixture.calls.ledger.summary() == money


def test_same_truncation_cannot_refresh_existing_correction_grant(tmp_path, monkeypatch):
    fixture = CompletedReviewFixture(tmp_path, monkeypatch)
    parent = fixture.fail_review()
    child = fixture.dispatch("check_candidate")
    fixture.truncated_tasks.add(child.task_id)
    with pytest.raises(FrameworkError) as error:
        fixture.execute(child)
    fixture.repo.report_failure(child.task_id, error.value.code, str(error.value))
    assert error.value.code == "model_output_truncated"
    with fixture.repo.workspace.connection() as db:
        first = review_corrections.original(fixture.repo, db, parent.task_id)
        second = review_corrections.original(fixture.repo, db, child.task_id)
        assert first["original_operation_id"] != second["original_operation_id"]
        assert review_corrections._grant_key(fixture.repo, db, parent, first) == review_corrections._grant_key(fixture.repo, db, child, second)
        varied = {**second, "diagnostics": [{**second["diagnostics"][0], "message": "different prose"}],
                  "delivery_failure": {**second["delivery_failure"], "completion_tokens": 99999}}
        assert review_corrections._grant_key(fixture.repo, db, child, varied) == review_corrections._grant_key(fixture.repo, db, child, second)
    states = fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
    assert next(item for item in states if item["original_task_id"] == child.task_id)["status"] == "unavailable"
    assert not any(assignment.get("correction_of") == child.task_id
        for action in fixture.repo.legal_actions(fixture.repo.observe()) for assignment in action.get("assignments", ()))


def test_valid_scientific_negative_after_delivery_correction_is_not_another_draw(tmp_path, monkeypatch):
    fixture = CompletedReviewFixture(tmp_path, monkeypatch)
    parent = fixture.fail_review()
    child = fixture.dispatch("check_candidate")
    fixture.negative_tasks.add(child.task_id)
    fixture.execute(child)
    assert fixture.repo.receipt(child.task_id).status == "recorded"
    assessments = [record for record in fixture.repo.observe().research[0]["proposal"]["artifacts"]
                   if record["kind"] == "assessment" and record["task_id"] == child.task_id]
    assert len(assessments) == 1 and assessments[0]["data"]["findings"][0]["blocking"]
    assert feedback(fixture, child) is None
    assert not any(assignment.get("correction_of") == child.task_id
        for action in fixture.repo.legal_actions(fixture.repo.observe()) for assignment in action.get("assignments", ()))


def test_raw_only_review_feedback_survives_native_x40_continuation(tmp_path, monkeypatch):
    from edara.framework.storage import live_repository
    from test_scientific_continuation import facts, inputs_for, pause_after_http_error, planned, successor, switch

    fixture = CompletedReviewFixture(tmp_path, monkeypatch)
    parent = fixture.fail_review()
    pause_after_http_error(fixture, monkeypatch)
    old = fixture.repo
    with old.workspace.connection() as db:
        parser = json.loads(db.execute("SELECT data FROM documents WHERE run_id=?", (old.run_id,)).fetchone()[0])["parser"]
    validate = live_repository.validate_live_configuration
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda cfg, settings: {
        **validate(cfg, settings), "parser_identity": parser})
    before, money, sent = facts(old), fixture.calls.ledger.summary(), len(fixture.sent)
    plan = planned(fixture, inputs_for(fixture, parser))
    retained = successor(fixture, plan)
    assert facts(old) == before and len(fixture.sent) == sent
    switch(fixture, retained)
    assert fixture.calls.ledger.summary() == money
    assert not any(item.get("work_kind") == "extract" for item in retained.legal_actions(retained.observe()))
    child = fixture.dispatch("check_candidate")
    assert child.correction_of == parent.task_id
    package = retained.package(child)
    assert package.review_submission_feedback["origin_run_id"] == old.run_id
    assert package.review_submission_feedback["original_response"] is None
    assert package.review_submission_feedback["original_raw_response"]
    assert not retained.science_reads(child.task_id)
    with retained.workspace.connection() as db:
        assert db.execute("SELECT parent_id FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()[0] == parent.budget_scope_id
    fixture.execute(child)
    assert retained.receipt(child.task_id).status == "recorded" and retained.science_reads(child.task_id)
    assert facts(old) == before
    assert fixture.calls.ledger.summary()["held_microusd"] == money["held_microusd"]
    rows, sent = deepcopy(fixture.calls.rows()), len(fixture.sent)
    fixture.reopen()
    fixture.execute(child)
    assert fixture.calls.rows() == rows and len(fixture.sent) == sent and facts(old) == before


@pytest.mark.parametrize("tamper", ["fingerprint", "wire", "metering", "unknown", "unsettled"])
def test_raw_truncation_requires_exact_settled_original_proof(tmp_path, monkeypatch, tamper):
    fixture = CompletedReviewFixture(tmp_path, monkeypatch)
    parent = fixture.fail_review()
    row = task_operations(fixture, parent)[-1]
    assert feedback(fixture, parent) is not None
    with fixture.repo.workspace.transaction() as db:
        identity = row["operation_id"]
        if tamper in {"unknown", "unsettled"}:
            phase = "outcome_unknown" if tamper == "unknown" else "received_unsettled"
            db.execute("UPDATE operations SET phase=?,cost=NULL,hold=100 WHERE operation_id=?", (phase, identity))
        elif tamper == "metering":
            meter = json.loads(db.execute("SELECT data FROM operation_metering WHERE operation_id=?", (identity,)).fetchone()[0])
            meter["output_tokens"] += 1
            db.execute("UPDATE operation_metering SET data=? WHERE operation_id=?", (dump(meter), identity))
        elif tamper == "fingerprint":
            raw = deepcopy(row["raw_response"])
            raw["request_fingerprint"] = "other-request"
            db.execute("UPDATE operation_raw_responses SET reference=? WHERE operation_id=?", (dump(fixture.repo.blobs.put(raw)), identity))
        else:
            request = deepcopy(row["request"])
            request["prepared_call"]["body"]["max_tokens"] += 1
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(fixture.repo.blobs.put(request)), identity))
        assert review_corrections.original(fixture.repo, db, parent.task_id) is None
