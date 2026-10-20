"""Source-only maintenance resumes native pending local reads without a model retry."""
from copy import deepcopy
import sqlite3
from types import SimpleNamespace

from langchain_core.messages import messages_from_dict, messages_to_dict
import ormsgpack
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.runtime.ownership import own_run
from edara.framework.storage import execution_maintenance as maintenance
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.run_repository import dump
from test_catalog_feedback_maintenance import protected_state
from test_execution_maintenance import specification
from test_execution_source_proof import frozen_specification
from test_readonly_batches import batch_worker, calls_for, tool_limit, tool_rows
from test_single_action_agent import worker


def locked_batch(tmp_path, monkeypatch, *, extra_tool_allowance=0):
    repo, task, calls, requests, wires, spans = batch_worker(tmp_path, monkeypatch, count=3)
    if extra_tool_allowance:
        task = tool_limit(repo, task, len(spans) + extra_tool_allowance)
    original = repo.read_span

    def locked(assigned, span_id):
        if span_id == spans[-1].span_id:
            raise sqlite3.OperationalError("database is locked")
        return original(assigned, span_id)

    with own_run(repo.root), monkeypatch.context() as interruption:
        interruption.setattr(repo, "read_span", locked)
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            worker(repo, task, calls)
    repo.pause(True)
    thread = f"{repo.run_id}/worker/{task.task_id}"
    with sqlite3.connect((repo.root / "checkpoints.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        checkpoint = db.execute("SELECT checkpoint_id FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' "
            "ORDER BY checkpoint_id DESC LIMIT 1", (thread,)).fetchone()[0]
        error = dict(db.execute("SELECT * FROM writes WHERE thread_id=? AND checkpoint_ns='' AND checkpoint_id=? "
            "AND channel='__error__' AND idx=-1", (thread, checkpoint)).fetchone())
        completed = db.execute("SELECT COUNT(*) FROM writes WHERE thread_id=? AND checkpoint_ns='' AND checkpoint_id=? "
            "AND channel='messages'", (thread, checkpoint)).fetchone()[0]
    assert error["type"] == "msgpack"
    assert ormsgpack.unpackb(error["value"]) == "OperationalError('database is locked')"
    assert completed > 0 and len(tool_rows(repo, task)) == len(spans)
    assert spans[-1].span_id not in {read.span_id for read in repo.science_reads(task.task_id)}
    target = {"operation_id": task.task_id + "/worker/0", "checkpoint_id": checkpoint, "error_task_id": error["task_id"]}
    return SimpleNamespace(repo=repo, task=task, calls=calls, requests=requests, wires=wires,
        spans=spans, thread=thread, target=target, error=error)


def guard_spec(fixture):
    spec = specification(fixture.repo)
    spec.update(local_read_batch_guards=[deepcopy(fixture.target)],
        reason="Concurrent local read receipts left native pending tools after a SQLite lock error.",
        repair_evidence="Native batch, exact pending write and source-only checkpoint recovery verified offline.")
    return spec


def test_local_read_maintenance_preserves_facts_and_resumes_only_unfinished_tools(tmp_path, monkeypatch):
    fixture = locked_batch(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    spec = frozen_specification(repo, fixture.calls, tmp_path, changed="framework/storage/readonly_tools.py")
    spec.update(unsent_operations=[], local_read_batch_guards=[deepcopy(fixture.target)])
    before, rows, sends = protected_state(repo), deepcopy(fixture.calls.rows()), len(fixture.requests)
    reads = repo.science_reads(task.task_id)
    plan = maintenance.preview(repo, spec)
    assert protected_state(repo) == before
    assert plan["local_read_batch_guards"][0]["operation_id"] == fixture.target["operation_id"]
    assert not plan["grants"] and not plan["replay"] and not plan.get("unknown_recovery")
    receipt = maintenance.apply(repo, plan)
    assert maintenance.apply(repo, plan) == receipt
    assert protected_state(repo) == before and fixture.calls.rows() == rows and len(fixture.requests) == sends
    with repo.workspace.connection() as db:
        assert not maintenance.recovered_task(db, task.task_id)
        assert not db.execute("SELECT 1 FROM metadata WHERE key=?", (maintenance.PREFIX + "task:" + task.task_id,)).fetchone()
    assert task.task_id in repo.observe().pending_task_ids
    repo.verify_source_version()
    with monkeypatch.context() as old_source:
        old_source.setattr("edara.framework.storage.run_repository.source_version", lambda: spec["from_source"])
        with pytest.raises(FrameworkError) as caught:
            repo.verify_source_version()
        assert caught.value.code == "source_version_mismatch"
    resumed = []
    original = repo.read_span

    def track(assigned, span_id):
        resumed.append(span_id)
        return original(assigned, span_id)

    monkeypatch.setattr(repo, "read_span", track)
    repo.pause(False)
    result = worker(repo, task, AsyncCalls(repo))
    batch_span_ids = {span.span_id for span in fixture.spans}
    assert [span for span in resumed if span in batch_span_ids] == [fixture.spans[-1].span_id]
    assert all(read in result.read_set for read in reads)
    assert {span.span_id for span in fixture.spans} <= {read.span_id for read in result.read_set}
    assert {review.verdict for review in result.draft.reviews} == {"insufficient"}
    assert len(fixture.requests) == sends + 1  # Only the next worker request; the read batch response was reused.
    after_rows = fixture.calls.rows()
    assert all(next(row for row in after_rows if row["operation_id"] == old["operation_id"]) == old for old in rows)
    assert repo.submit(task, result).status == "recorded"
    completed, budget, sends = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.requests)
    assert worker(repo, task, AsyncCalls(repo)) == result
    assert fixture.calls.rows() == completed and fixture.calls.ledger.summary() == budget
    assert len(fixture.requests) == sends and len(tool_rows(repo, task)) == len(fixture.spans)


@pytest.mark.parametrize("defect", ["checkpoint", "error_task", "unknown", "unsettled", "mixed_remote",
    "missing_error", "different_error", "missing_admission", "wire", "missing_raw", "duplicate", "cancelled"])
def test_local_read_maintenance_rejects_unproved_or_changed_evidence(tmp_path, monkeypatch, defect):
    fixture = locked_batch(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    spec = guard_spec(fixture)
    target = spec["local_read_batch_guards"][0]
    if defect == "checkpoint":
        target["checkpoint_id"] = "not-the-current-checkpoint"
    elif defect == "error_task":
        target["error_task_id"] = "another-tool-task"
    elif defect == "duplicate":
        spec["local_read_batch_guards"].append(deepcopy(target))
    elif defect in {"missing_error", "different_error"}:
        with sqlite3.connect(repo.root / "checkpoints.sqlite") as db:
            criteria = (fixture.thread, target["checkpoint_id"], target["error_task_id"])
            if defect == "missing_error":
                db.execute("DELETE FROM writes WHERE thread_id=? AND checkpoint_id=? AND task_id=? AND channel='__error__'", criteria)
            else:
                db.execute("UPDATE writes SET value=? WHERE thread_id=? AND checkpoint_id=? AND task_id=? AND channel='__error__'",
                    (ormsgpack.packb("OperationalError('disk I/O error')"), *criteria))
    else:
        with repo.workspace.transaction() as db:
            row = repo._operation(db, target["operation_id"])
            if defect in {"unknown", "unsettled"}:
                db.execute("UPDATE operations SET phase=? WHERE operation_id=?",
                    ("outcome_unknown" if defect == "unknown" else "received_unsettled", target["operation_id"]))
            elif defect == "cancelled":
                db.execute("UPDATE tasks SET cancelled=1 WHERE task_id=?", (task.task_id,))
            elif defect == "missing_admission":
                db.execute("DELETE FROM tools WHERE operation_id=?", (task.task_id + "/read-0",))
            elif defect == "missing_raw":
                db.execute("DELETE FROM operation_raw_responses WHERE operation_id=?", (target["operation_id"],))
            elif defect == "mixed_remote":
                response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))])[0]
                response.tool_calls[-1].update(name="search", args={"query": "new remote acquisition"})
                ref = repo.blobs.put(messages_to_dict([response])[0])
                db.execute("UPDATE operations SET response_ref=? WHERE operation_id=?", (dump(ref), target["operation_id"]))
            elif defect == "wire":
                request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
                request["prepared_call"]["body"]["messages"][-1]["content"] = "Different unrecorded context"
                db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?",
                    (dump(repo.blobs.put(request)), target["operation_id"]))
    before, sends = protected_state(repo), len(fixture.requests)
    with pytest.raises(FrameworkError):
        maintenance.preview(repo, spec)
    assert protected_state(repo) == before and len(fixture.requests) == sends


def test_local_read_guard_rejects_another_admitted_local_batch_for_original_checkpoint(tmp_path, monkeypatch):
    fixture = locked_batch(tmp_path, monkeypatch, extra_tool_allowance=3)
    repo, task = fixture.repo, fixture.task
    replacement = calls_for(tuple(reversed(fixture.spans)), prefix="another-admitted-batch")
    repo.record_readonly_batch(task, replacement)
    assert len(tool_rows(repo, task)) == 2 * len(fixture.spans)
    with repo.workspace.transaction() as db:
        row = repo._operation(db, fixture.target["operation_id"])
        response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))])[0]
        response = response.model_copy(update={"tool_calls": replacement})
        ref = repo.blobs.put(messages_to_dict([response])[0])
        db.execute("UPDATE operations SET response_ref=? WHERE operation_id=?", (dump(ref), row["operation_id"]))
    before, sends = protected_state(repo), len(fixture.requests)
    with pytest.raises(FrameworkError):
        maintenance.preview(repo, guard_spec(fixture))
    assert protected_state(repo) == before and len(fixture.requests) == sends
