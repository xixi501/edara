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


def test_ui_does_not_publish_legacy_accepted_after_selected_idea_revision(tmp_path):
    from edara.framework.research.service import ResearchService
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    try:
        service = ResearchService(db.conn)
        selected = service.get_version(service.current_selection()["version_id"])
        service.create_version({"artifact_id": selected["artifact_id"], "kind": "idea", "expected_head": selected["version_id"],
            "topic_contract_version": selected["topic_contract_version"], "idempotency_key": "ui-edit-selected",
            "reason": "Revise the scientific prediction", "execution_context": {"source": "human", "actor": "user"},
            "payload": {**selected["payload"], "prediction": "A newly revised outcome needs an independent assessment."}})
    finally:
        db.close()
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]
    assert run["proposal_status"] == "stale"
    assert run["historical_review_verdict"] == "accepted_with_limits"
    assert run["review_verdict"] is None
    prefix = f"/api/runs/{run['run_id']}"
    assert client.get(prefix + "/proposal").json()["status"] == "stale"
    assert client.get(prefix + "/versions").json()["current"] is None
    assert next(s for s in client.get(prefix + "/pipeline").json()["stages"] if s["id"] == "proposal")["state"] == "stale"


def test_ui_proposal_snapshot_uses_one_database_version(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    path = f"/api/runs/{run_id}/proposal"
    original = client.get(path).json()
    (workspace / "proposal.md").write_text("# Unrelated export", encoding="utf-8")
    (workspace / "proposal.json").write_text('{"title":"Unrelated export"}', encoding="utf-8")
    db = Database(workspace / "research.db")
    db.execute("INSERT INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
               "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("other-review", "p3", "p3_proposal", "other-proposal", "f" * 64,
                "rejected", "[]", "other", "{}", "later"))
    db.execute("INSERT INTO rubric_evaluations VALUES(?,?,?,?,?,?,?)",
               ("other-evaluation", "other-proposal", "v1", "other", "rejected", "[]", "later"))
    db.conn.commit()
    db.close()
    actual = client.get(path).json()
    assert actual["proposal_id"] == original["proposal_id"]
    assert actual["markdown"] == original["markdown"]
    assert actual["hash"] == original["hash"]
    assert actual["review"] == original["review"]
    assert actual["rubric"] == original["rubric"]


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
    assert data["schema_version"] == "policy-research/v2"
    assert data["status"] == "inspected"
    assert isinstance(data["decision"], dict) and "action" in data["decision"]
    assert all(item["action"] not in {"run_p2", "run_p3", "stop"} for item in data["legal_actions"])
    assert data["state"]["research_protocol"] is True
    assert isinstance(data["state"]["research_blockers"], list)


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


def test_ui_legacy_policy_controls_cannot_invent_execution_identity(tmp_path):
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
    response = client.post(f"/api/runs/{run_id}/policy-runs/policy-test/pause", json={
        "action": "pause", "expected_control_revision": 0, "idempotency_key": "pause", "reason": "Pause the run"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "legacy_unbound"


def test_ui_legacy_policy_resume_does_not_rebind_stored_config(tmp_path, monkeypatch):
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
    client = TestClient(app)
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/policy-runs/policy-resume/resume", json={
        "action": "resume", "expected_control_revision": 0, "idempotency_key": "resume", "reason": "Resume the run"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "legacy_unbound"


def test_ui_policy_start_fake_worker(tmp_path):
    import time
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/policy-runs/start",
                           json={"mode": "fake", "execute": True,
                                 "budget_microusd": 1000, "idempotency_key": "start-fixture"})
    assert response.status_code == 202
    policy_run_id = response.json()["policy_run_id"]
    for _ in range(100):
        runs = client.get(f"/api/runs/{run_id}/policy-runs").json()["runs"]
        if any(item["policy_run_id"] == policy_run_id and item["status"] == "waiting" for item in runs):
            break
        time.sleep(0.05)
    else:
        raise AssertionError("The unconfigured offline Policy must reach an explicit resource wait")
    current = next(item for item in runs if item["policy_run_id"] == policy_run_id)
    assert current["status"] == "waiting"
    assert current["historical_policy_status"] == "waiting"
    assert current["execution"]["status"] == "waiting"
    assert current["execution"]["config"]["policy_protocol"] == "tree-pipeline/v2"
    assert "resume" in current["execution"]["available_actions"]


def test_ui_create_topic_without_upload(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace], data_root=tmp_path / "workbench-data"))
    response = client.post("/api/topics", data={"topic": "A new evidence topic", "mode": "scout"})
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "scout"
    assert any(item["run_id"] == data["run_id"] for item in client.get("/api/runs").json()["runs"])


def test_ui_create_topic_with_pdf_upload(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace], data_root=tmp_path / "workbench-data"))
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
                       json={"amount_microusd": 1000, "actor": "test", "reason": "continue", "idempotency_key": "grant"}).status_code == 422
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-budget-ui/skip-optional").status_code == 422


def test_ui_write_connect_and_actions_blocked_on_readonly_workspaces(tmp_path):
    import os
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.ui.server import Workspace

    for mode in ("marker", "chmod"):
        sub = tmp_path / mode
        sub.mkdir()
        ws = _workspace(sub)
        db_path = ws / "research.db"
        before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
        if mode == "marker":
            (ws / ".readonly").write_text("", encoding="utf-8")
        else:
            os.chmod(db_path, 0o444)
            os.chmod(ws, 0o555)
        try:
            ws_obj = Workspace(ws)
            with pytest.raises(FrameworkError) as err:
                ws_obj.write_connect()
            assert err.value.code == "readonly_workspace"

            client = TestClient(create_app([ws]))
            run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            proposal = client.get(f"/api/runs/{run_id}/proposal").json()

            act_resp = client.post(
                f"/api/runs/{run_id}/actions",
                json={
                    "action": "approve_proposal",
                    "actor": "reviewer-1",
                    "reason": "must be blocked on readonly workspace",
                    "target_kind": "proposal",
                    "target_sha": proposal["hash"],
                },
            )
            assert act_resp.status_code == 409
            assert act_resp.json()["detail"] == "Workspace is read-only"

            rubric_resp = client.post(
                f"/api/runs/{run_id}/rubric-actions",
                json={
                    "action": "reject_candidate",
                    "version": "v1",
                    "actor": "reviewer-1",
                    "reason": "must also be blocked on readonly workspace",
                },
            )
            assert rubric_resp.status_code == 409
            assert rubric_resp.json()["detail"] == "Workspace is read-only"

            assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha
        finally:
            if mode == "chmod":
                os.chmod(ws, 0o755)
                os.chmod(db_path, 0o644)


def test_ui_external_workspace_cache_and_readonly_isolation(tmp_path, monkeypatch):
    import tempfile
    import edara.framework.ui.human_dossier as hd_mod
    from edara.framework.ui.server import Workspace

    # 1. With data_root=None, even a writable 0o755 workspace writes translations to temp cache, not deliveries/.
    ext_dir = tmp_path / "external_no_marker"
    ext_dir.mkdir()
    ext_ws = _workspace(ext_dir)
    deliveries = ext_ws / "deliveries"
    monkeypatch.setattr(
        hd_mod,
        "default_translation_profile",
        lambda: {"model": "fake-translator", "base_url": "http://local", "api_key": "test"},
    )
    monkeypatch.setattr(
        hd_mod,
        "_call_openai_json",
        lambda profile, *, system_prompt, user_payload, timeout=120: {
            "translations": {
                item["block_id"]: "直译：" + item["en_text"]
                for item in (user_payload.get("blocks") or user_payload.get("repair_blocks") or [])
            }
        },
    )
    app_no_root = create_app([ext_ws], data_root=None)
    assert app_no_root.state.translation_cache_root == (
        Path(tempfile.gettempdir()) / "edara-workbench-cache" / "translation_cache"
    ).resolve()
    with TestClient(app_no_root) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        tr = client.post(f"/api/runs/{run_id}/human-dossier/translate")
        assert tr.status_code == 200, tr.text
        cache_file = Path(tr.json()["translation"]["cache_file"])
        assert cache_file.is_file()
        assert app_no_root.state.translation_cache_root in cache_file.parents
        assert not deliveries.exists() or list(deliveries.iterdir()) == []

    # 2. When data_root exists, mounting an external workspace outside data_root marks it read_only=True.
    data_root = tmp_path / "existing_data_root"
    data_root.mkdir()
    db_path = ext_ws / "research.db"
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    app_with_root = create_app([ext_ws], data_root=data_root)
    with TestClient(app_with_root) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        resp = client.post(
            f"/api/runs/{run_id}/actions",
            json={
                "action": "annotate",
                "actor": "reviewer-1",
                "reason": "external workspace outside existing data_root must be read-only",
            },
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Workspace is read-only"
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha
    assert Workspace(ext_ws).is_readonly() is False


@pytest.mark.parametrize("ro_mode", ["marker", "chmod", "external_data_root", "create_app_read_only"])
def test_ui_all_write_routes_return_409_on_readonly_workspace(tmp_path, ro_mode):
    import os

    sub = tmp_path / f"ro_{ro_mode}"
    sub.mkdir()
    ws = _workspace(sub)
    db_path = ws / "research.db"
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

    app_kwargs: dict = {}
    if ro_mode == "marker":
        (ws / ".readonly").write_text("", encoding="utf-8")
    elif ro_mode == "chmod":
        os.chmod(db_path, 0o444)
        os.chmod(ws, 0o555)
    elif ro_mode == "external_data_root":
        data_root = tmp_path / "existing_data_root"
        data_root.mkdir()
        app_kwargs["data_root"] = data_root
    elif ro_mode == "create_app_read_only":
        app_kwargs["read_only"] = True

    try:
        with TestClient(create_app([ws], **app_kwargs)) as client:
            run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            proposal = client.get(f"/api/runs/{run_id}/proposal").json()
            human_ctx = {"source": "human", "actor": "user"}

            write_cases = [
                # resource_api.py
                (
                    f"/api/runs/{run_id}/research-requests/req-1/resources",
                    {
                        "execution_id": "exec-1",
                        "execution_profile_version": "prof-1",
                        "expected_revision": 0,
                        "expected_control_revision": 0,
                        "expected_mandate_version": None,
                        "idempotency_key": "ro-res",
                        "actor": "user",
                        "reason": "blocked readonly resource supply",
                    },
                ),
                # policy_api.py
                (
                    f"/api/runs/{run_id}/research-requests/req-1/responses",
                    {
                        "expected_mandate_version": None,
                        "idempotency_key": "ro-resp",
                        "answer": "blocked",
                        "actor": "user",
                    },
                ),
                # experiment_api.py (all 5 write routes)
                (
                    f"/api/runs/{run_id}/experiment-commands",
                    {
                        "action": "execute_experiment",
                        "mode": "fake",
                        "budget_microusd": 0,
                        "idempotency_key": "ro-ec",
                        "reason": "blocked experiment command",
                    },
                ),
                (
                    f"/api/runs/{run_id}/experiments",
                    {
                        "mode": "fake",
                        "budget_microusd": 0,
                        "idempotency_key": "ro-exp",
                        "reason": "blocked experiment",
                    },
                ),
                (
                    f"/api/runs/{run_id}/resource-preparations",
                    {
                        "mode": "fake",
                        "budget_microusd": 0,
                        "idempotency_key": "ro-rp",
                        "reason": "blocked resource preparation",
                    },
                ),
                (
                    f"/api/runs/{run_id}/writing-handoffs",
                    {
                        "mode": "fake",
                        "budget_microusd": 0,
                        "idempotency_key": "ro-wh",
                        "reason": "blocked writing handoff",
                    },
                ),
                (
                    f"/api/runs/{run_id}/experiment-authorizations",
                    {
                        "mode": "fake",
                        "budget_microusd": 0,
                        "idempotency_key": "ro-ea",
                        "reason": "blocked experiment authorization",
                    },
                ),
                # execution_api.py (all 9 write routes)
                (
                    f"/api/runs/{run_id}/executions",
                    {
                        "kind": "policy",
                        "parameters": {"mode": "fake", "budget_microusd": 1000, "idempotency_key": "ro-ex"},
                    },
                ),
                (
                    f"/api/runs/{run_id}/budget/open",
                    {"amount_microusd": 1000, "idempotency_key": "ro-bo", "actor": "user", "reason": "blocked budget open"},
                ),
                (
                    f"/api/runs/{run_id}/budget/grants",
                    {"amount_microusd": 1000, "idempotency_key": "ro-bg", "actor": "user", "reason": "blocked budget grant"},
                ),
                (
                    f"/api/runs/{run_id}/executions/exec-1/controls",
                    {
                        "action": "pause",
                        "expected_control_revision": 0,
                        "idempotency_key": "ro-ct",
                        "actor": "user",
                        "reason": "blocked control",
                    },
                ),
                (
                    f"/api/runs/{run_id}/executions/exec-1/preparation-policy",
                    {
                        "request_id": "req-1",
                        "expected_preview_id": "p-1",
                        "expected_control_revision": 0,
                        "idempotency_key": "ro-pp",
                        "actor": "user",
                        "reason": "blocked preparation policy",
                    },
                ),
                (
                    f"/api/runs/{run_id}/executions/exec-1/technical-recovery",
                    {
                        "expected_preview_id": "p-1",
                        "expected_control_revision": 0,
                        "idempotency_key": "ro-tr",
                        "actor": "user",
                        "reason": "blocked technical recovery",
                    },
                ),
                (
                    f"/api/runs/{run_id}/executions/exec-1/model-recovery",
                    {
                        "expected_preview_id": "p-1",
                        "expected_control_revision": 0,
                        "idempotency_key": "ro-mr",
                        "actor": "user",
                        "reason": "blocked model recovery",
                    },
                ),
                (
                    f"/api/runs/{run_id}/operations/op-1/reconciliations",
                    {
                        "expected_request_hash": "h-1",
                        "evidence": {"kind": "saved_raw", "raw_id": "r-1"},
                        "idempotency_key": "ro-rec",
                        "actor": "user",
                        "reason": "blocked reconciliation",
                    },
                ),
                (
                    f"/api/runs/{run_id}/operations/op-1/output-recoveries",
                    {
                        "expected_request_hash": "h-1",
                        "evidence": {"kind": "saved_raw", "raw_id": "r-1"},
                        "idempotency_key": "ro-out",
                        "actor": "user",
                        "reason": "blocked output recovery",
                    },
                ),
                # research_api.py (all 6 write routes)
                (
                    f"/api/runs/{run_id}/artifacts/art-1/versions",
                    {
                        "artifact_id": "art-1",
                        "kind": "idea",
                        "payload": {},
                        "expected_head": None,
                        "topic_contract_version": "tc-1",
                        "idempotency_key": "ro-ver",
                        "reason": "blocked artifact version",
                        "execution_context": human_ctx,
                    },
                ),
                (
                    f"/api/runs/{run_id}/promotions",
                    {
                        "candidate_version_id": "v-1",
                        "expected_candidate_head": "v-1",
                        "expected_topic_contract_version": "tc-1",
                        "expected_selection_revision": 0,
                        "review_bundle_id": "b-1",
                        "binding_fingerprint": "fp-1",
                        "idempotency_key": "ro-prom",
                        "reason": "blocked promotion",
                        "execution_context": human_ctx,
                    },
                ),
                (
                    f"/api/runs/{run_id}/reviews",
                    {
                        "version_id": "v-1",
                        "expected_head": "v-1",
                        "expected_topic_contract_version": "tc-1",
                        "idempotency_key": "ro-rev",
                        "mode": "fake",
                        "budget_microusd": 0,
                        "execution_context": human_ctx,
                    },
                ),
                (
                    f"/api/runs/{run_id}/reviews/b-1/recover",
                    {
                        "expected_binding_fingerprint": "fp-1",
                        "idempotency_key": "ro-rev-rec",
                        "execution_context": human_ctx,
                    },
                ),
                (
                    f"/api/runs/{run_id}/rollbacks",
                    {"preview": {}, "idempotency_key": "ro-rb", "execution_context": human_ctx},
                ),
                (
                    f"/api/runs/{run_id}/versions/restore",
                    {"preview": {}, "idempotency_key": "ro-rst", "execution_context": human_ctx},
                ),
                # workbench_api.py (both write routes)
                (
                    f"/api/runs/{run_id}/rounds/start",
                    {"preview": {}, "idempotency_key": "ro-round", "execution_context": human_ctx},
                ),
                (
                    f"/api/runs/{run_id}/topic-contract/versions",
                    {
                        "payload": {
                            "topic": "Blocked contract edit",
                            "questions": [{"rq_id": "rq1", "question": "Blocked?"}],
                            "scope_rq_ids": ["rq1"],
                            "required_rq_ids_by_stage": {"idea": ["rq1"], "method": ["rq1"], "proposal": ["rq1"]},
                        },
                        "expected_version": None,
                        "idempotency_key": "ro-tc",
                        "reason": "blocked contract update",
                        "execution_context": human_ctx,
                    },
                ),
                # reader_and_quickstart.py
                (
                    f"/api/runs/{run_id}/downstream-feedback",
                    {
                        "feedback": {"target_version_id": "v-1"},
                        "idempotency_key": "ro-fb",
                        "actor": "downstream-experiment",
                    },
                ),
                # server.py (all 5 write routes)
                (
                    f"/api/runs/{run_id}/actions",
                    {
                        "action": "approve_proposal",
                        "actor": "reviewer-1",
                        "reason": "blocked action",
                        "target_kind": "proposal",
                        "target_sha": proposal["hash"],
                    },
                ),
                (
                    f"/api/runs/{run_id}/rubric-actions",
                    {
                        "action": "reject_candidate",
                        "version": "v1",
                        "actor": "reviewer-1",
                        "reason": "blocked rubric action",
                    },
                ),
                (
                    f"/api/runs/{run_id}/policy-runs/start",
                    {
                        "mode": "fake",
                        "execute": True,
                        "budget_microusd": 1000,
                        "idempotency_key": "ro-pol",
                    },
                ),
                (
                    f"/api/runs/{run_id}/policy-runs/pol-1/budget",
                    {
                        "amount_microusd": 1000,
                        "actor": "user",
                        "reason": "blocked policy budget",
                        "idempotency_key": "ro-pol-bud",
                    },
                ),
                (
                    f"/api/runs/{run_id}/policy-runs/pol-1/pause",
                    {
                        "action": "pause",
                        "expected_control_revision": 0,
                        "idempotency_key": "ro-pol-ctrl",
                        "actor": "user",
                        "reason": "blocked policy control",
                    },
                ),
            ]

            for url, payload in write_cases:
                resp = client.post(url, json=payload)
                assert resp.status_code == 409, f"{ro_mode} {url} returned {resp.status_code}: {resp.text}"
                assert resp.json()["detail"] == "Workspace is read-only", f"{ro_mode} {url}: {resp.json()}"

            # Also verify GET /api/runs/{run_id}/policy succeeds cleanly in read-only mode
            policy_resp = client.get(f"/api/runs/{run_id}/policy")
            assert policy_resp.status_code == 200

        assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha
    finally:
        if ro_mode == "chmod":
            os.chmod(ws, 0o755)
            os.chmod(db_path, 0o644)


def test_ui_cli_readonly_flag_passes_read_only_true(tmp_path, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from edara.framework.ui import cli, server

    captured = {}

    def fake_create_app(workspaces, **kwargs):
        captured["workspaces"] = workspaces
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(server, "create_app", fake_create_app)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)

    assert cli.main(["--workspace", str(tmp_path), "--readonly"]) == 0
    assert captured["kwargs"].get("read_only") is True

    captured.clear()
    assert cli.main(["--workspace", str(tmp_path)]) == 0
    assert "read_only" not in captured["kwargs"]
