"""Plan-terminal batches keep explicit authority, receipts and scientific evidence."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.ui.server import create_app
from tests.framework.test_topic_batch import fixture_batch
from tests.framework.test_research_api import _legacy


def plan_config():
    return {"mode": "fake", "budget_microusd": 1000, "authorization_scope": "research_plan",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "plan_reviewed"}}


def plan_batch(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=1, maximum=1)
    manifest["entries"][0]["config"] = plan_config()
    return batch, manifest, workers


def test_plan_batch_freezes_target_without_preparation_or_compute(tmp_path):
    batch, manifest, workers = plan_batch(tmp_path)
    value = batch._normalize(manifest)
    config = value["entries"][0]["config"]
    assert config["authorization_scope"] == "research_plan"
    assert config["research_tree"]["completion_target"] == "plan_reviewed"
    assert not config.get("preparation") and not config.get("experiment")
    assert value["resources"] == []
    assert not batch.path.exists() and workers.launches == []


def test_existing_topic_cannot_change_frozen_tree_goal_during_batch_preview(tmp_path):
    batch, manifest, workers = plan_batch(tmp_path)
    path = Path(manifest["entries"][0]["workspace"]) / "research.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE policy_research_tree_config(singleton INTEGER PRIMARY KEY, data_json TEXT NOT NULL)")
        conn.execute("INSERT INTO policy_research_tree_config VALUES(1,?)", (json.dumps({
            "protocol": "priority-dfs/v1", "completion_target": "preparation_ready",
            "authorization_scope": "research_preparation"}),))
    before = path.read_bytes()
    with pytest.raises(FrameworkError) as error:
        batch._normalize(manifest)
    assert error.value.code == "batch_topic_goal_conflict"
    assert not batch.path.exists() and workers.launches == []
    assert path.read_bytes() == before


def test_plan_terminal_is_not_restarted_or_claimed_as_preparation(tmp_path):
    batch, manifest, workers = plan_batch(tmp_path)
    batch.create(manifest, idempotency_key="create")
    started = batch.tick(manifest["batch_id"])["entries"][0]
    workers.finish(started, "completed", {"status": "plan_reviewed", "version_id": "not-a-scientific-proof"})
    restored = BatchService(batch.path, worker_manager=workers)
    state = restored.tick(manifest["batch_id"])
    entry = state["entries"][0]
    assert state["status"] == "completed"
    assert state["completion_targets"] == ["plan_reviewed"]
    assert entry["status"] == entry["completion_target"] == "plan_reviewed"
    assert entry["authorization_scope"] == "research_plan"
    assert entry["reported_completion"] == "plan_reviewed"
    assert entry["final_version_id"] == "not-a-scientific-proof"
    assert entry["scientific_qualification"] is None and entry["goal_verified"] is False
    assert entry["wait_reason"] is None
    assert entry["timing"]["finished_at"]
    assert len(workers.launches) == 1
    with pytest.raises(FrameworkError) as error:
        restored.control(manifest["batch_id"], entry["entry_id"], "resume", idempotency_key="no-restart")
    assert error.value.code == "execution_terminal"
    assert len(workers.launches) == 1


def test_mismatched_completion_is_exposed_without_rewriting_original_result(tmp_path):
    batch, manifest, workers = plan_batch(tmp_path)
    batch.create(manifest, idempotency_key="create")
    entry = batch.tick(manifest["batch_id"])["entries"][0]
    original = {"status": "preparation_ready", "preparation_id": "wrong-goal-receipt"}
    workers.finish(entry, "completed", original)
    result = batch.snapshot(manifest["batch_id"])["entries"][0]
    assert result["status"] == "failed"
    assert result["wait_reason"] == "batch_completion_target_mismatch"
    assert result["reported_completion"] == "preparation_ready"
    assert result["deliverables"] == [] and result["goal_verified"] is False
    db = Database(Path(entry["workspace"])/"research.db")
    try:
        saved = RuntimeService(db.conn).get_execution(entry["execution_id"])
        assert saved["status"] == "completed" and saved["result"] == original
    finally:
        db.close()


def test_batch_preview_returns_frozen_plan_target_without_starting(tmp_path):
    workspace = _legacy(tmp_path/"topic")
    app = create_app([workspace], data_root=tmp_path/"data")
    payload = {key:value for key,value in plan_config().items() if key != "budget_microusd"}
    profile = app.state.profile_store.save_execution("plan", payload,
        expected_version=None, idempotency_key="plan-profile")
    with TestClient(app) as client:
        run = client.get("/api/runs").json()["runs"][0]["run_id"]
        response = client.post("/api/batches/preview", json={"batch_id":"plan-preview",
            "idempotency_key":"preview", "authorized_total_microusd":1000, "max_active_topics":1,
            "entries":[{"entry_id":"one", "run_id":run, "allocation_microusd":1000,
                "mode":"fake", "execution_profile_version":profile["version_id"]}]})
        assert response.status_code == 200, response.text
        assert response.json()["entries"] == [{"entry_id":"one", "completion_target":"plan_reviewed",
            "authorization_scope":"research_plan", "allocation_microusd":1000}]
        assert response.json()["resources"] == [] and response.json()["started"] is False
        assert not (tmp_path/"data/batch-registry.db").exists()


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_saved_tree_goal_never_overrides_runtime_control(tmp_path, control):
    batch, manifest, workers = plan_batch(tmp_path)
    batch.create(manifest, idempotency_key="create")
    entry = batch.tick(manifest["batch_id"])["entries"][0]
    path = Path(entry["workspace"])/"research.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE policy_research_tree_cursor(singleton INTEGER PRIMARY KEY,data_json TEXT NOT NULL)")
        conn.execute("INSERT INTO policy_research_tree_cursor VALUES(1,?)", (json.dumps({
            "status":"plan_reviewed", "active_branch_id":None, "final_version_id":"retained-plan"}),))
    batch.control(manifest["batch_id"], entry["entry_id"], control,
        idempotency_key="user-control", reason="Preserve explicit runtime control")
    projected = batch.snapshot(manifest["batch_id"])["entries"][0]
    assert projected["status"] != "plan_reviewed"
    assert projected["desired_control"] == control
    assert projected["goal_verified"] is False
    assert projected["deliverables"][0] == {"kind":"reviewed_plan", "version_id":"retained-plan"}


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_prior_qualified_plan_does_not_count_as_current_paused_or_stopped_goal(tmp_path, monkeypatch, control):
    """Projection retains old R1 proof but does not score a controlled entry as complete."""
    from edara.framework.execution import batch as batch_module
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.research.service import ResearchService

    batch, manifest, workers = plan_batch(tmp_path)
    db = Database(Path(manifest["entries"][0]["workspace"])/"research.db")
    try:
        RuntimeService(db.conn).initialize()
    finally:
        db.close()
    created = batch.create(manifest, idempotency_key="create")
    entry = created["entries"][0]
    path = Path(entry["workspace"])/"research.db"
    conclusion = {"conclusion_id":"prior-conclusion", "job_id":"prior-job",
                  "version_id":"prior-plan", "status":"plan_reviewed"}
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE policy_research_tree_cursor(singleton INTEGER PRIMARY KEY,data_json TEXT NOT NULL)")
        conn.execute("INSERT INTO policy_research_tree_cursor VALUES(1,?)", (json.dumps({
            "status":"plan_reviewed", "active_branch_id":None, "final_version_id":"prior-plan"}),))
        conn.execute("CREATE TABLE policy_science_conclusions(data_json TEXT NOT NULL)")
        conn.execute("INSERT INTO policy_science_conclusions VALUES(?)", (json.dumps(conclusion),))

    # This service test supplies a valid prior proof to isolate batch control projection.
    # Genuine independent-review eligibility is covered by the single-Topic E2E.
    original_has_table = batch_module.has_table
    monkeypatch.setattr(batch_module, "has_table",
        lambda conn, table: table == "research_versions" or original_has_table(conn, table))
    monkeypatch.setattr(ResearchService, "get_version",
        lambda self, identity: {"version_id":identity, "kind":"experiment_plan"})
    monkeypatch.setattr(ResearchService, "eligibility",
        lambda self, identity: {"qualification":"eligible", "review_completed":True,
                               "required_reviewers":1, "completed_reviewers":1})
    monkeypatch.setattr(PolicyScienceService, "_conclusion_applicable",
        lambda self, saved: saved == conclusion)
    before = batch.snapshot(manifest["batch_id"])["entries"][0]
    assert before["goal_verified"] is False and before["execution_id"] is None
    assert not before['delivery_verified'] and not before['plan_reviewed_verified']
    assert before["completion_origin"] == "prior_topic_record"

    state = batch.control(manifest["batch_id"], entry["entry_id"], control,
        idempotency_key="explicit-control", reason="Retain paused or stopped batch entry")
    projected = state["entries"][0]
    assert projected["status"] == ("paused" if control == "pause" else "stopped")
    assert projected["goal_verified"] is False
    assert projected["scientific_qualification"]["qualification"] == "eligible"
    assert projected["final_conclusion_id"] == "prior-conclusion"
    assert projected["completion_origin"] == "prior_topic_record"
    assert projected["deliverables"] == [{"kind":"reviewed_plan", "version_id":"prior-plan"}]
    assert projected["execution_id"] is None and workers.launches == []
    with sqlite3.connect(path) as conn:
        assert json.loads(conn.execute("SELECT data_json FROM policy_science_conclusions").fetchone()[0]) == conclusion
