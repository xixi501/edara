from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.ui.server import create_app
from tests.framework.test_p3_slice import _p2_workspace, _p3_runner


def _workspace(tmp_path: Path) -> Path:
    workspace = _p2_workspace(tmp_path)
    runner = _p3_runner(workspace)
    try:
        assert runner.run()["status"] == "done"
    finally:
        runner.close()
    return workspace


def test_ui_api_reads_proposal_and_evidence(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    run_id = runs[0]["run_id"]
    summary = client.get(f"/api/runs/{run_id}").json()
    assert summary["proposal_status"] == "accepted_with_limits"
    assert summary["counts"]["evidence"] > 0
    pipeline = client.get(f"/api/runs/{run_id}/pipeline").json()["stages"]
    assert any(stage["id"] == "proposal" and stage["state"] == "done" for stage in pipeline)
    evidence = client.get(f"/api/runs/{run_id}/evidence").json()
    assert evidence["papers"]
    assert evidence["evidence"]
    assert evidence["claims"]
    proposal = client.get(f"/api/runs/{run_id}/proposal").json()
    assert "# " in proposal["markdown"]
    assert proposal["review"]["verdict"] == "accepted_with_limits"
    ledger = client.get(f"/api/runs/{run_id}/ledger").json()
    assert ledger["calls"]
    assert client.get(f"/api/runs/{run_id}/baseline").json()["available"] is False


def test_ui_index_and_read_only(tmp_path):
    workspace = _workspace(tmp_path)
    before = hashlib.sha256((workspace / "research.db").read_bytes()).hexdigest()
    client = TestClient(create_app([workspace]))
    response = client.get("/")
    assert response.status_code == 200
    assert "E-DARA" in response.text
    for _ in range(2):
        client.get("/api/runs")
    after = hashlib.sha256((workspace / "research.db").read_bytes()).hexdigest()
    assert before == after


def test_ui_human_action_is_audited_and_does_not_change_review(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    proposal = client.get(f"/api/runs/{run_id}/proposal").json()
    response = client.post(f"/api/runs/{run_id}/actions", json={
        "action": "approve_proposal", "actor": "reviewer-1", "reason": "evidence chain checked",
        "target_kind": "proposal", "target_sha": proposal["hash"]})
    assert response.status_code == 200
    action = response.json()["action"]
    assert action["action"] == "approve_proposal"
    assert action["prev_sha"] == "genesis"
    second = client.post(f"/api/runs/{run_id}/actions", json={
        "action": "annotate", "actor": "reviewer-1", "reason": "watch RL boundary",
        "target_kind": "proposal", "target_sha": proposal["hash"]})
    assert second.status_code == 200
    actions = client.get(f"/api/runs/{run_id}/actions").json()["actions"]
    assert len(actions) == 2
    assert actions[0]["prev_sha"] == actions[1]["payload_sha"]
    updated = client.get(f"/api/runs/{run_id}/proposal").json()
    assert updated["human_decision"]["action"] == "annotate"
    assert updated["status"] == "accepted_with_limits"


def test_ui_human_action_rejects_stale_hash(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/actions", json={
        "action": "approve_proposal", "actor": "reviewer-1", "reason": "checked",
        "target_kind": "proposal", "target_sha": "stale"})
    assert response.status_code == 409
