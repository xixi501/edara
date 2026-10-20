"""Saved-request measurement never replays research or exposes payload text."""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from tools.framework_context_audit import audit_saved_requests, encoded, request_measurements


def test_saved_context_measurement_keeps_history_and_detects_repeated_bodies(tmp_path):
    text = "synthetic source condition and unresolved objection; " * 20
    context = {"kind": "task_package", "package": {"historical_artifact_ids": ["old"]},
               "artifacts": [{"artifact_id": "old", "data": {"text": text}}],
               "mandatory_spans": [{"text": text}]}
    request = {"prepared_call": {"body": {"messages": [{"role": "user", "content": json.dumps(context)}]}}}
    result = request_measurements(request)
    assert result["historical_artifact_count"] == 1
    assert result["repeated_leaf_bytes"] == len(text.encode())
    assert result["components_bytes"]["historical_artifact_bodies"] > 0
    assert text not in json.dumps(result)


def saved_workspace(tmp_path):
    root = tmp_path / "saved"
    blobs = root / "runs" / "run" / "blobs"
    blobs.mkdir(parents=True)
    request = {"credential_env": "DO_NOT_EXPOSE_FIXTURE_NAME", "messages": [{"type": "human", "data": {
        "content": json.dumps({"role": "policy", "observation": {"tasks": ["only-fixture"]}, "legal_actions": []})}}]}
    raw = encoded(request)
    digest = hashlib.sha256(raw).hexdigest()
    blob = blobs / (digest + ".json")
    blob.write_bytes(raw)
    with sqlite3.connect(root / "application.sqlite") as db:
        db.executescript("CREATE TABLE runs(run_id TEXT,source_version TEXT);"
                         "CREATE TABLE tasks(run_id TEXT,task_id TEXT,data TEXT);"
                         "CREATE TABLE operations(run_id TEXT,task_id TEXT,operation_id TEXT,request_ref TEXT,kind TEXT);")
        db.execute("INSERT INTO runs VALUES ('run','frozen-fixture')")
        for task_id, kind in (("policy", "synthetic"), ("private", "external_evaluation")):
            db.execute("INSERT INTO tasks VALUES ('run',?,?)", (task_id, json.dumps({"role": "policy", "work_kind": kind})))
            db.execute("INSERT INTO operations VALUES ('run',?,?,?,'model')", (task_id, task_id + "/call",
                json.dumps({"run_id": "run", "sha256": digest, "size_bytes": len(raw)})))
    return root, blob


def test_saved_context_audit_is_readonly_and_excludes_private_evaluation(tmp_path):
    root, _ = saved_workspace(tmp_path)
    database = root / "application.sqlite"
    before = database.read_bytes()
    report = audit_saved_requests(root, ["run"])
    assert report["requests_measured"] == 1 and report["snapshot_stable"]
    assert report["real_run_writes"] == report["model_calls"] == 0
    assert "DO_NOT_EXPOSE" not in json.dumps(report)
    assert database.read_bytes() == before
    assert not Path(str(database) + "-wal").exists()


def test_saved_context_audit_rejects_changed_blob(tmp_path):
    root, blob = saved_workspace(tmp_path)
    blob.write_bytes(blob.read_bytes() + b" ")
    with pytest.raises(ValueError, match="content differs"):
        audit_saved_requests(root, ["run"])


def test_saved_context_audit_recognizes_full_review_resubmission_without_correction_of(tmp_path):
    root, _ = saved_workspace(tmp_path)
    packet = {"kind": "task_package", "package": {"submission_feedback": {"original_task_id": "failed-review"}}}
    raw = encoded({"messages": [{"type": "human", "data": {"content": json.dumps(packet)}}]})
    digest = hashlib.sha256(raw).hexdigest()
    (root / "runs" / "run" / "blobs" / (digest + ".json")).write_bytes(raw)
    with sqlite3.connect(root / "application.sqlite") as db:
        db.execute("UPDATE tasks SET data=? WHERE task_id='policy'",
                   (json.dumps({"role": "reviewer", "work_kind": "review", "correction_of": None}),))
        db.execute("UPDATE operations SET request_ref=? WHERE task_id='policy'",
                   (json.dumps({"run_id": "run", "sha256": digest, "size_bytes": len(raw)}),))
    report = audit_saved_requests(root, ["run"])
    assert set(report["representatives"]) == {"correction_reviewer"}
