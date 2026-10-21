from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p4b.experiment import P4bExperiment
from edara.framework.p4b.fake import heuristic_generate, heuristic_judge
from edara.framework.scout.fake import heuristic_search
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.scout.runner import ScoutRunner
from edara.framework.p1a.db import Database
from edara.framework.p3.db import ensure_schema as ensure_p3
from edara.framework.p3.rubrics import RubricRegistry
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


def test_ui_comparison_aggregates_runs(tmp_path):
    workspace = _workspace(tmp_path)
    p4b = P4bExperiment(workspace, generator_client=FixtureJsonClient(p4b_generate=heuristic_generate),
                        judge_client=FixtureJsonClient(p4b_judge=heuristic_judge), repeats=2)
    try:
        p4b.run()
    finally:
        p4b.close()
    client = TestClient(create_app([workspace]))
    data = client.get("/api/comparison").json()
    assert data["overall"]["topics"] == 1
    assert data["topics"][0]["claims"] > 0
    assert data["topics"][0]["verdict"] in {"provisional_positive", "inconclusive"}
    assert data["overall"]["by_baseline"]["B1"]["n"] == 2


def test_ui_rubric_candidate_and_reject(tmp_path):
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    ensure_p3(db)
    registry = RubricRegistry(db)
    version = registry.create_candidate(
        scope_key="sandbox", parent_version="v1", criteria=registry.criteria("v1"),
        rationale="ui test candidate", supporting_runs=["ui-test"])
    db.close()
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    data = client.get(f"/api/runs/{run_id}/rubrics").json()
    assert any(item["version"] == version and item["status"] == "draft" for item in data["versions"])
    response = client.post(f"/api/runs/{run_id}/rubric-actions", json={
        "action": "reject_candidate", "version": version, "actor": "reviewer-1",
        "reason": "not enough held-out validation"})
    assert response.status_code == 200
    data = client.get(f"/api/runs/{run_id}/rubrics").json()
    assert any(item["version"] == version and item["status"] == "rejected" for item in data["versions"])
    actions = client.get(f"/api/runs/{run_id}/actions").json()["actions"]
    assert actions[0]["target_kind"] == "rubric_version"


def test_ui_references_are_marked_reference_only(tmp_path):
    workspace = _workspace(tmp_path)
    scout = ScoutRunner(workspace, FakeSearchClient(heuristic_search), mode="fake", max_queries=1)
    try:
        scout.run("graph neural networks")
    finally:
        scout.close()
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    data = client.get(f"/api/runs/{run_id}/references").json()
    assert data["reference_only"] is True
    assert data["hits"]
    assert all(item["status"] == "reference" for item in data["hits"])


def test_ui_policy_plan(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    data = client.get(f"/api/runs/{run_id}/policy").json()
    assert data["decision"]["action"] in {"run_p3", "run_p4b", "stop"}
    assert data["state"]["papers"] >= 0


def test_ui_versions_exposes_current_and_history(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    data = client.get(f"/api/runs/{run_id}/versions").json()
    assert data["current"]
    assert data["versions"]
    assert data["versions"][0]["current"] is True


def test_ui_policy_runs_read_only(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    data = client.get(f"/api/runs/{run_id}/policy-runs").json()
    assert "runs" in data


def test_ui_policy_pause_and_cancel(tmp_path):
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    from edara.framework.policy.db import ensure_schema
    db = Database(workspace / "research.db")
    ensure_schema(db)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
               "budget_microusd,config_sha256,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("policy-test", str(workspace), "fake", "fake", "fake", 2, 1000, "0" * 64, "running", "now"))
    db.conn.commit(); db.close()
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-test/pause").status_code == 200
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-test/cancel").status_code == 200


def test_ui_policy_resume_uses_stored_config(tmp_path, monkeypatch):
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    from edara.framework.policy.db import ensure_schema
    db = Database(workspace / "research.db")
    ensure_schema(db)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
               "budget_microusd,config_sha256,config_json,status,started_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("policy-resume", str(workspace), "fake", "fake", "fake", 1, 1000, "0" * 64,
                '{"mode":"fake","max_steps":1,"budget_microusd":1000,"execute":false}', "paused", "now"))
    db.conn.commit(); db.close()
    app = create_app([workspace])
    seen = {}
    monkeypatch.setattr(app.state.policy_workers, "resume",
                        lambda path, run_id, config: seen.update({"run_id": run_id, "config": config}))
    client = TestClient(app)
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/policy-runs/policy-resume/resume")
    assert response.status_code == 200
    assert response.json()["status"] == "resumed"
    assert seen["run_id"] == "policy-resume"


def test_ui_policy_start_fake_worker(tmp_path):
    import time
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/policy-runs/start",
                           json={"mode": "fake", "execute": True, "max_steps": 1,
                                 "budget_microusd": 1000})
    assert response.status_code == 200
    policy_run_id = response.json()["policy_run_id"]
    for _ in range(20):
        runs = client.get(f"/api/runs/{run_id}/policy-runs").json()["runs"]
        if any(item["policy_run_id"] == policy_run_id and item["status"] == "done" for item in runs):
            break
        time.sleep(0.05)
    else:
        raise AssertionError("fake policy worker did not finish")


def test_ui_create_topic_without_upload(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    response = client.post("/api/topics", data={"topic": "A new evidence topic", "mode": "scout"})
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "scout"
    assert any(item["run_id"] == data["run_id"] for item in client.get("/api/runs").json()["runs"])


def test_ui_create_topic_with_pdf_upload(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    response = client.post("/api/topics", data={"topic": "Upload topic", "mode": "upload"},
                           files=[("files", ("paper.pdf", b"%PDF-1.4 fixture", "application/pdf"))])
    assert response.status_code == 200
    data = response.json()
    assert data["documents"]
    assert list((Path(data["workspace"]) / "inputs").glob("*.pdf"))


def test_ui_budget_and_skip_optional(tmp_path):
    workspace = _workspace(tmp_path)
    from edara.framework.p1a.db import Database
    from edara.framework.policy.db import ensure_schema
    db = Database(workspace / "research.db")
    ensure_schema(db)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
               "budget_microusd,config_sha256,config_json,status,started_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("policy-budget-ui", str(workspace), "fake", "fake", "fake", 1, 1000, "0" * 64,
                '{"mode":"fake","max_steps":1,"budget_microusd":1000,"execute":false}', "paused_budget", "now"))
    db.conn.commit(); db.close()
    app = create_app([workspace]); client = TestClient(app)
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-budget-ui/budget",
                       json={"amount_microusd": 1000, "actor": "test", "reason": "continue"}).status_code == 200
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-budget-ui/skip-optional").status_code == 200
