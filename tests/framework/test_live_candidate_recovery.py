"""Candidate recovery and projected package Gates through live/fake production graphs."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.science_sources import digest
from live_candidate_fixture import LiveCandidateFixture


def operations(repo, task_id):
    with repo.workspace.connection() as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM operations WHERE run_id=? AND task_id=? ORDER BY operation_id", (repo.run_id, task_id))]


def consumption(repo):
    with repo.workspace.connection() as db:
        return [tuple(row) for row in db.execute(
            "SELECT operation_id,owner_id FROM consumption WHERE run_id=? ORDER BY operation_id", (repo.run_id,))]


def correction_bindings(repo):
    with repo.workspace.connection() as db:
        return [tuple(row) for row in db.execute(
            "SELECT key,value FROM metadata WHERE key LIKE 'review-correction:%' ORDER BY key")]


def test_nonempty_acquisition_candidate_submission_uses_projected_frozen_package(tmp_path, monkeypatch):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    task = fixture.prepare_candidate()
    repo = fixture.repo
    stored = repo.package(task).model_dump(mode="json")
    stored_hash = digest(stored)
    assert stored["acquisition_outcomes"]
    acquisition = next(t for t in repo.tasks() if t.work_kind == "acquire")
    assert any(item["task_id"] == acquisition.task_id and item["method_fulfilled"]
               for item in stored["acquisition_outcomes"])
    assert repo.receipt(acquisition.task_id).status == "recorded"
    candidate = next(a for a in repo.inspect("candidate") if a["artifact_id"] in task.input_artifact_ids)
    original_candidate = json.dumps(candidate, sort_keys=True)
    fixture.execute(task)
    assert repo.receipt(task.task_id).status == "recorded"
    assert repo.package(task).model_dump(mode="json") == stored
    assert digest(repo.package(task).model_dump(mode="json")) == stored_hash
    delivered = [c for c in fixture.contexts if c.get("package", {}).get("task_id") == task.task_id]
    assert delivered and all(not c["package"].get("acquisition_outcomes") for c in delivered)
    # Every other frozen field reaches the actual model request unchanged.
    expected_projection = {key: value for key, value in stored.items() if key != "acquisition_outcomes"}
    assert all(c["package"] == expected_projection for c in delivered)
    assert set(stored["required_span_ids"]) <= {r.span_id for r in repo.science_reads(task.task_id)}
    assert set(stored["artifact_ids"]) <= {r.artifact_id for r in repo.proposal_reads(task.task_id)}
    assert any(a["kind"] == "assessment" and a["task_id"] == task.task_id for a in repo.inspect("proposal"))
    assert json.dumps(next(a for a in repo.inspect("candidate") if a["artifact_id"] == candidate["artifact_id"]),
                      sort_keys=True) == original_candidate
    reads = repo.science_reads(task.task_id), repo.proposal_reads(task.task_id)
    receipt = repo.receipt(task.task_id)
    rows = operations(repo, task.task_id)
    assert len(rows) == 3 and all(r["send_count"] == 1 and r["cost"] == 140 and r["hold"] == 0 for r in rows)
    assert {operation for operation, owner in consumption(repo) if owner == receipt.commit_id} == {
        row["operation_id"] for row in rows}
    before = fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary(), consumption(repo)
    fixture.reopen()
    fixture.execute(task)
    assert (fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary(), consumption(fixture.repo)) == before
    assert (fixture.repo.science_reads(task.task_id), fixture.repo.proposal_reads(task.task_id)) == reads


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_worker_result"])
def test_second_candidate_format_failure_is_delivered_to_bound_reviewer_and_recovers(tmp_path, monkeypatch, boundary):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    task = fixture.prepare_candidate()
    fixture.bad_task = task.task_id
    with pytest.raises(FrameworkError) as failed:
        fixture.execute(task)
    assert failed.value.code == "invalid_model_output"
    fixture.repo.report_failure(task.task_id, failed.value.code, str(failed.value))
    assert len(fixture.bad_replies) == 3
    with fixture.repo.workspace.connection() as db:
        repair = dict(db.execute("SELECT * FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone())
    history = json.loads(repair["data"])["attempts"]
    assert len(history) == 2 and all(item["code"] == "invalid_model_output" for item in history)
    assert history[-1]["operation_id"] == repair["original_operation_id"] + "/format-repair-2"
    parent_rows = operations(fixture.repo, task.task_id)
    assert len(parent_rows) == 5
    assert all(row["send_count"] == 1 and row["cost"] == 140 and row["hold"] == 0 for row in parent_rows)
    state = next(row for row in fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
                 if row["original_task_id"] == task.task_id)
    assert state["status"] == "available"
    child = fixture.dispatch("check_candidate")
    assert child.correction_of == task.task_id
    assert child.input_artifact_ids == task.input_artifact_ids and child.subject_id == task.subject_id
    with fixture.repo.workspace.connection() as db:
        scope = dict(db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone())
    assert scope["parent_id"] == task.budget_scope_id
    assert scope["limit_microusd"] == state["remaining"]["microusd"]
    assert child.resources.budget_usd == state["remaining"]["microusd"] / 1_000_000
    assert child.resources.max_model_calls == state["remaining"]["model_calls"]
    bindings = correction_bindings(fixture.repo)
    assert len(bindings) == 1
    child_package = fixture.repo.package(child).model_dump(mode="json")
    ledger_before = fixture.calls.ledger.summary()
    interrupted = []

    def fault(at, identity):
        if (boundary == "after_response_saved" and at == boundary and not interrupted
                and identity.startswith(child.task_id + "/worker/")
                and fixture.last_worker_reply == (child.task_id, "ProposalDraft")):
            interrupted.append(identity)
            raise RuntimeError("candidate correction saved before settlement")

    async def hook(at, identity):
        if boundary == "after_worker_result" and at == boundary and identity == child.task_id:
            interrupted.append(identity)
            raise RuntimeError("candidate correction checkpoint before submit")

    fixture.calls.fault = fault
    with pytest.raises(RuntimeError, match="candidate correction"):
        fixture.execute(child, hook=hook)
    assert len(interrupted) == 1 and fixture.repo.receipt(child.task_id) is None
    incomplete_rows = operations(fixture.repo, child.task_id)
    assert len(incomplete_rows) == 3
    if boundary == "after_response_saved":
        captured = next(row for row in incomplete_rows if row["operation_id"] == interrupted[0])
        assert captured["phase"] == "received_unsettled" and captured["cost"] is None
        assert fixture.calls.ledger.row(interrupted[0])["raw_response"]
        assert captured["hold"] > 0
    sends_at_cut = len(fixture.sent)
    fixture.reopen()
    fixture.execute(child)
    assert len(fixture.sent) == sends_at_cut
    feedback = next(c["package"]["review_submission_feedback"] for c in fixture.contexts
                    if c.get("package", {}).get("task_id") == child.task_id)
    assert feedback["original_operation_id"] == repair["original_operation_id"]
    assert feedback["original_payload"] == fixture.bad_replies[0]
    assert feedback["failed_format_operation_id"] == history[-1]["operation_id"]
    assert feedback["failed_format_payload"] == fixture.bad_replies[-1]
    assert feedback["failed_format_attempts"] == history
    actual_failed = next(row for row in parent_rows if row["operation_id"] == history[-1]["operation_id"])
    assert feedback["failed_format_response"] == json.loads(actual_failed["response_ref"])
    assert feedback["diagnostics"] == child_package["review_submission_feedback"]["diagnostics"]
    assert feedback["input_bindings"] == child_package["review_submission_feedback"]["input_bindings"]
    receipt = fixture.repo.receipt(child.task_id)
    assert receipt.status == "recorded"
    assert fixture.repo.package(child).model_dump(mode="json") == child_package
    child_rows = operations(fixture.repo, child.task_id)
    assert len(child_rows) == 3
    assert all(row["send_count"] == 1 and row["cost"] == 140 and row["hold"] == 0 for row in child_rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == ledger_before["spent_microusd"] + 420
    assert fixture.calls.ledger.summary()["held_microusd"] == 0
    assert {operation for operation, owner in consumption(fixture.repo) if owner == receipt.commit_id} == {
        row["operation_id"] for row in child_rows}
    assert not {row["operation_id"] for row in parent_rows} & {operation for operation, _ in consumption(fixture.repo)}
    assert operations(fixture.repo, task.task_id) == parent_rows
    assert correction_bindings(fixture.repo) == bindings
    with fixture.repo.workspace.connection() as db:
        assert dict(db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()) == scope
        assert dict(db.execute("SELECT * FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()) == repair
    assert task.task_id in fixture.repo.observe().blocked_task_ids
    state = next(row for row in fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
                 if row["original_task_id"] == task.task_id)
    assert state["status"] == "handled" and state["successor_task_ids"] == [child.task_id]
    before = fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary(), consumption(fixture.repo)
    fixture.reopen()
    fixture.execute(child)
    assert fixture.replay_policy()["decision"]["task_ids"] == [child.task_id]
    assert (fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary(), consumption(fixture.repo)) == before
    assert correction_bindings(fixture.repo) == bindings
    with fixture.repo.workspace.connection() as db:
        assert dict(db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()) == scope
