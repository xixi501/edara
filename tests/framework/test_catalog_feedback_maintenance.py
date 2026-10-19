"""A catalog feedback deployment preserves failed work and existing successors."""
from copy import deepcopy
import hashlib
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.runtime import science
from edara.framework.storage import execution_maintenance as maintenance
from edara.framework.storage.run_repository import dump
from test_execution_maintenance import specification
from test_execution_source_proof import frozen_specification
from test_source_read_feedback import SourceReadFixture


FAILURE = "Source screening exceeds this task's source grant"


def failed_catalogue(tmp_path, monkeypatch, *, catalogue="correct"):
    fixture = SourceReadFixture(tmp_path, monkeypatch, catalogue=catalogue)
    with monkeypatch.context() as old_execution:
        old_execution.setattr(science, "_catalog_screening_ids", lambda *args: ())
        with pytest.raises(FrameworkError) as caught:
            fixture.execute()
    assert caught.value.code == "scope_violation" and str(caught.value) == FAILURE
    fixture.repo.report_failure(fixture.task.task_id, caught.value.code, str(caught.value))
    fixture.repo.pause(True)
    return fixture


def guard_spec(repo, task_id):
    spec = specification(repo)
    spec.update(catalog_screening_guards=[task_id],
        reason="Saved catalog-only author screening lacked the existing ToolStrategy feedback.",
        repair_evidence="Isolated catalog feedback, grant boundaries and checkpoint reuse verified.")
    return spec


def protected_state(repo):
    with repo.workspace.connection() as db:
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        facts = {table: sorted(tuple(row) for row in db.execute(f'SELECT * FROM "{table}"'))
                 for table in tables if table not in {"metadata", "runs"}}
        runs = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY run_id")]
        for row in runs:
            row.pop("source_version")
        metadata = [tuple(row) for row in db.execute("SELECT * FROM metadata ORDER BY key")
                    if not row[0].startswith(maintenance.PREFIX + "receipt:")]
    with sqlite3.connect((repo.root / "checkpoints.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        checkpoint = hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()
    return facts, runs, metadata, checkpoint


def last_worker(fixture):
    with fixture.repo.workspace.connection() as db:
        return dict(db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' "
            "ORDER BY rowid DESC LIMIT 1", (fixture.repo.run_id, fixture.task.task_id)).fetchone())


def test_catalog_guard_changes_only_execution_binding_and_retains_failed_task(tmp_path, monkeypatch):
    fixture = failed_catalogue(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    spec = frozen_specification(repo, fixture.calls, tmp_path, changed="framework/runtime/science.py")
    spec.update(unsent_operations=[], catalog_screening_guards=[task.task_id])
    before, rows, sends = protected_state(repo), deepcopy(fixture.calls.rows()), len(fixture.sent)
    plan = maintenance.preview(repo, spec)
    assert protected_state(repo) == before
    assert not plan["grants"] and not plan["replay"] and not plan.get("unknown_recovery")
    assert plan["catalog_screening_guards"][0]["task_id"] == task.task_id
    assert plan["catalog_screening_guards"][0]["catalog_source_ids"] == [fixture.catalogue_source]
    receipt = maintenance.apply(repo, plan)
    assert maintenance.apply(repo, plan) == receipt
    assert protected_state(repo) == before
    assert fixture.calls.rows() == rows and len(fixture.sent) == sends
    with repo.workspace.connection() as db:
        assert not maintenance.recovered_task(db, task.task_id)
        assert not db.execute("SELECT 1 FROM metadata WHERE key=?", (maintenance.PREFIX + "task:" + task.task_id,)).fetchone()
        assert db.execute("SELECT message FROM failures WHERE task_id=?", (task.task_id,)).fetchone()[0] == FAILURE
    assert task.task_id not in repo.observe().pending_task_ids
    repo.verify_source_version()
    monkeypatch.setattr("edara.framework.storage.run_repository.source_version", lambda: spec["from_source"])
    with pytest.raises(FrameworkError) as caught:
        repo.verify_source_version()
    assert caught.value.code == "source_version_mismatch"


def test_catalog_guard_preserves_existing_successor_checkpoint_without_resending(tmp_path, monkeypatch):
    fixture = failed_catalogue(tmp_path, monkeypatch)
    repo, failed_task = fixture.repo, fixture.task
    repo.pause(False)
    fixture.task = fixture.dispatch()
    successor = fixture.task
    fixture.worker_step = 0

    async def after_result(point, identity):
        if point == "after_worker_result":
            raise RuntimeError("pause after existing successor completed its worker")

    with pytest.raises(RuntimeError, match="existing successor"):
        fixture.execute(after_result)
    assert repo.receipt(successor.task_id) is None
    repo.pause(True)
    before, sends, rows = protected_state(repo), len(fixture.sent), deepcopy(fixture.calls.rows())
    plan = maintenance.preview(repo, guard_spec(repo, failed_task.task_id))
    maintenance.apply(repo, plan)
    assert protected_state(repo) == before
    assert successor.task_id in repo.observe().pending_task_ids
    assert failed_task.task_id not in repo.observe().pending_task_ids
    repo.pause(False)
    fixture.reopen()
    fixture.execute()
    assert fixture.repo.receipt(successor.task_id).status == "recorded"
    assert fixture.repo.receipt(failed_task.task_id) is None
    assert len(fixture.sent) == sends
    assert [{key: value for key, value in row.items() if key != "consumed_by"} for row in fixture.calls.rows()] == [
        {key: value for key, value in row.items() if key != "consumed_by"} for row in rows]
    final, sends = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == final and len(fixture.sent) == sends


@pytest.mark.parametrize("defect", ["ordinary_scope", "unknown", "unsettled", "wrong_task", "duplicate", "missing_wire", "tampered_wire", "missing_raw", "summary"])
def test_catalog_guard_rejects_unproved_or_ineligible_failure(tmp_path, monkeypatch, defect):
    fixture = failed_catalogue(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    spec = guard_spec(repo, task.task_id)
    row = last_worker(fixture)
    with repo.workspace.transaction() as db:
        if defect == "ordinary_scope":
            db.execute("UPDATE failures SET message=? WHERE task_id=?", ("Another scope violation", task.task_id))
        elif defect in {"unknown", "unsettled"}:
            db.execute("UPDATE operations SET phase=? WHERE operation_id=?",
                ("outcome_unknown" if defect == "unknown" else "received_unsettled", row["operation_id"]))
        elif defect == "missing_raw":
            db.execute("DELETE FROM operation_raw_responses WHERE operation_id=?", (row["operation_id"],))
        elif defect == "summary":
            db.execute("UPDATE operations SET kind='summary' WHERE operation_id=?", (row["operation_id"],))
        elif defect in {"missing_wire", "tampered_wire"}:
            request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
            if defect == "missing_wire":
                del request["prepared_call"]
            else:
                request["prepared_call"]["body"]["messages"][-1]["content"] = "Unsent replacement content"
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?",
                (dump(repo.blobs.put(request)), row["operation_id"]))
    if defect == "wrong_task":
        spec["catalog_screening_guards"] = [repo.root_task().task_id]
    elif defect == "duplicate":
        spec["catalog_screening_guards"].append(task.task_id)
    before, sends = protected_state(repo), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(repo, spec)
    assert protected_state(repo) == before and len(fixture.sent) == sends


@pytest.mark.parametrize("catalogue", ["foreign", "catalogue_read", "wrong_span", "wrong_module"])
def test_catalog_guard_cannot_hide_other_source_or_document_violation(tmp_path, monkeypatch, catalogue):
    fixture = failed_catalogue(tmp_path, monkeypatch, catalogue=catalogue)
    before, sends = protected_state(fixture.repo), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(fixture.repo, guard_spec(fixture.repo, fixture.task.task_id))
    assert protected_state(fixture.repo) == before and len(fixture.sent) == sends


def test_catalog_guard_does_not_reopen_submitted_science(tmp_path, monkeypatch):
    fixture = SourceReadFixture(tmp_path, monkeypatch, catalogue="correct")
    fixture.execute()
    fixture.repo.report_failure(fixture.task.task_id, "scope_violation", FAILURE)
    fixture.repo.pause(True)
    before, sends = protected_state(fixture.repo), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(fixture.repo, guard_spec(fixture.repo, fixture.task.task_id))
    assert protected_state(fixture.repo) == before and len(fixture.sent) == sends
