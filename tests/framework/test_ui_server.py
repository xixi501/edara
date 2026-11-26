from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, PromotionRequest, ReviewRequest, VersionRequest
from edara.framework.research.reviews import run_bundle
from edara.framework.research.service import ResearchService
from edara.framework.scout.db import ensure_schema as ensure_scout
from edara.framework.scout.fake import heuristic_search
from edara.framework.scout.runner import ScoutRunner
from edara.framework.scout.sources import FakeSearchClient
from edara.framework.ui.server import create_app


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "topic"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "topic.json").write_text(json.dumps({"topic": "Test topic", "mode": "scout", "documents": []}), encoding="utf-8")
    db = Database(workspace / "research.db")
    try:
        ensure_scout(db)
        RuntimeService(db.conn).initialize()
        OperationService(db.conn).initialize()
        svc = ResearchService(db.conn)
        svc.initialize()
        contract = svc.register_contract({
            "topic": "Test topic",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does the bounded contrast change the outcome?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
        })
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("p1", "Seed Paper", "fixture", "raw-hash-1", "fixture", "fake", "parsed", stamp),
            )
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ("s1", "p1", 1, "Results", "Observed a bounded effect.", "sec-hash-1", stamp),
            )
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("e1", "p1", "s1", "atom", "A bounded effect was observed.", "{}", "Observed a bounded effect.", "admitted", "accepted_with_limits", stamp),
            )
            gap_data = {
                "gap_id": "g1", "motif": "missing_bridge", "claim": "Gap claim.",
                "evidence_ids": ["e1"], "mechanism_ids": [], "conditions": [],
                "reason": "Missing comparison.", "rq_ids": ["rq-1"],
            }
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("material:gap:g1", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "g1", "data": gap_data}), stamp),
            )
        idea = svc.create_version(VersionRequest(
            artifact_id="idea-1", kind="idea", expected_head=None,
            topic_contract_version=contract["version_id"], idempotency_key="idea-1",
            reason="Initial idea", execution_context=ExecutionContext(source="test", actor="author"),
            payload={
                "title": "Bounded contrast", "gap_id": "g1", "operator": "measurement",
                "mechanism": "Measure the contrast under bounded conditions.",
                "prediction": "The contrast changes the outcome.",
                "falsifier": "No change under the contrast.",
                "evidence_ids": ["e1"], "mechanism_ids": [], "rq_ids": ["rq-1"],
            },
        ))
        for ver in (idea,):
            reviewers = fake_reviewers(db, overrides={"overall": "accepted_with_limits"})
            policy = svc.review_policy(ver["version_id"], reviewers=[r.descriptor() for r in reviewers])
            bundle = svc.prepare_review(ReviewRequest(
                version_id=ver["version_id"], expected_head=ver["version_id"],
                expected_topic_contract_version=contract["version_id"], idempotency_key="rev-" + ver["version_id"],
                mode="fake", execution_context=ExecutionContext(source="test", actor="operator"),
            ), policy)
            run_bundle(db, bundle["bundle_id"], reviewers)
        el_idea = svc.eligibility(idea["version_id"])
        svc.promote(PromotionRequest(
            candidate_version_id=idea["version_id"], expected_candidate_head=idea["version_id"],
            expected_topic_contract_version=contract["version_id"],
            expected_selection_revision=(svc.current_selection() or {}).get("selection_revision", 0),
            review_bundle_id=el_idea["review_bundle_id"], binding_fingerprint=el_idea["binding_fingerprint"],
            idempotency_key="prom-idea", reason="Promote idea", comparison_refs=(idea["version_id"],),
            execution_context=ExecutionContext(source="test", actor="selector"),
        ))
        method = svc.create_version(VersionRequest(
            artifact_id="method-1", kind="method", expected_head=None,
            topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
            idempotency_key="method-1", reason="Initial method",
            execution_context=ExecutionContext(source="test", actor="author"),
            payload={"title": "Bounded method", "steps": ["Compare conditions."], "validation": ["Check contrast."], "required_evidence": ["e1"]},
        ))
        reviewers = fake_reviewers(db, overrides={"overall": "accepted_with_limits"})
        policy = svc.review_policy(method["version_id"], reviewers=[r.descriptor() for r in reviewers])
        bundle = svc.prepare_review(ReviewRequest(
            version_id=method["version_id"], expected_head=method["version_id"],
            expected_topic_contract_version=contract["version_id"], idempotency_key="rev-" + method["version_id"],
            mode="fake", execution_context=ExecutionContext(source="test", actor="operator"),
        ), policy)
        run_bundle(db, bundle["bundle_id"], reviewers)
        proposal = svc.create_version(VersionRequest(
            artifact_id="proposal-1", kind="proposal", expected_head=None,
            topic_contract_version=contract["version_id"], dependency_version_ids=(method["version_id"],),
            idempotency_key="proposal-1", reason="Initial proposal",
            execution_context=ExecutionContext(source="test", actor="author"),
            payload={
                "title": "Bounded proposal", "problem": "Contrast unmeasured.", "gap": "Missing contrast.",
                "idea": "Measure contrast.", "method": ["Compare conditions."], "validation": ["Check contrast."],
                "rq_coverage": {"rq-1": "direct"},
                "claims": [{"section": "method", "text": "Bounded contrast claim.", "evidence_ids": ["e1"]}],
            },
        ))
        reviewers = fake_reviewers(db, overrides={"overall": "accepted_with_limits"})
        policy = svc.review_policy(proposal["version_id"], reviewers=[r.descriptor() for r in reviewers])
        bundle = svc.prepare_review(ReviewRequest(
            version_id=proposal["version_id"], expected_head=proposal["version_id"],
            expected_topic_contract_version=contract["version_id"], idempotency_key="rev-" + proposal["version_id"],
            mode="fake", execution_context=ExecutionContext(source="test", actor="operator"),
        ), policy)
        run_bundle(db, bundle["bundle_id"], reviewers)
        _ensure_mandate(db.conn, contract["version_id"])
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES('op-job-1','fixture','fixture','p2','done','{}',?)",
                (stamp,),
            )
            op_payload = {"operation_id": "op-1", "job_id": "op-job-1", "kind": "author", "provider": "fake", "model": "fixture"}
            conn.execute(
                "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,request_hash,"
                "request_json,prepared_json,profile_json,recovery_policy_json,created_at,kind,provider,model) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("op-1", "op-job-1", "exec-fixture", "scope-1", "work-1", digest(op_payload),
                 "{}", "{}", "{}", "{}", stamp, "author", "fake", "fixture"),
            )
            conn.execute(
                "INSERT INTO execution_attempts(operation_id,number,execution_id,action_scope_id,job_id,owner_json,"
                "quote_microusd,cost_microusd,held_microusd,transport_status,billing_status,retry_at,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("op-1", 1, "exec-fixture", "scope-1", "op-job-1", "{}", 10, 10, 0, "received_raw", "settled", None, stamp),
            )
    finally:
        db.close()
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
    assert not any(stage["id"] in {"review", "baseline"} for stage in pipeline)
    evidence = client.get(f"/api/runs/{run_id}/evidence").json()
    assert evidence["papers"]
    assert evidence["evidence"]
    assert evidence["claims"]
    proposal = client.get(f"/api/runs/{run_id}/proposal").json()
    assert "# " in proposal["markdown"]
    assert proposal["review"]["verdict"] == "accepted_with_limits"
    ledger = client.get(f"/api/runs/{run_id}/ledger").json()
    assert ledger["calls"]
    assert client.get(f"/api/runs/{run_id}/baseline").status_code == 410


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
    db.execute(
        "INSERT INTO research_versions(version_id,artifact_id,kind,revision_number,parent_version_id,lineage_id,"
        "content_hash,canonicalization_version,topic_contract_version,payload_json,dependencies_json,"
        "evidence_json,materials_json,requirements_json,provenance_json,job_id,created_at) "
        "VALUES('other-ver','other-art','proposal',1,NULL,'other-art','h','c','tc','{}','[]','[]','[]','[]','{}','j','later')"
    )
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


def test_ui_retired_legacy_audit_and_write_routes_return_410(tmp_path):
    workspace = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    proposal = client.get(f"/api/runs/{run_id}/proposal").json()

    assert client.get("/api/comparison").status_code == 410
    for route in (
        "/actions",
        "/rubrics",
        "/baseline",
        "/review-inbox",
        "/statepoints",
        "/topic-core",
        "/workbench-state?view=full",
        "/executions/exec-1/technical-recovery-preview",
    ):
        resp = client.get(f"/api/runs/{run_id}{route}")
        assert resp.status_code == 410, f"GET {route} -> {resp.status_code}"

    post_410_cases = [
        (
            f"/api/runs/{run_id}/actions",
            {
                "action": "approve_proposal",
                "actor": "reviewer-1",
                "reason": "retired action",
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
                "reason": "retired rubric action",
            },
        ),
        (f"/api/runs/{run_id}/policy-runs/pol-1/skip-optional", {}),
        (
            f"/api/runs/{run_id}/policy-runs/pol-1/switch-profile",
            {"policy_model_config": "p1"},
        ),
        (
            f"/api/runs/{run_id}/policy-runs/pol-1/rollback",
            {"statepoint": "sp-1"},
        ),
        (
            f"/api/runs/{run_id}/executions/exec-1/technical-recovery",
            {
                "expected_preview_id": "p-1",
                "expected_control_revision": 0,
                "idempotency_key": "ret-tr",
                "actor": "user",
                "reason": "retired technical recovery",
            },
        ),
    ]
    for url, payload in post_410_cases:
        resp = client.post(url, json=payload)
        assert resp.status_code == 410, f"POST {url} -> {resp.status_code}: {resp.text}"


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


def _ensure_legacy_policy_runs(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS policy_runs ("
        "policy_run_id TEXT PRIMARY KEY, workspace TEXT NOT NULL, mode TEXT NOT NULL, policy_model TEXT NOT NULL, "
        "audit_model TEXT, max_steps INTEGER NOT NULL, budget_microusd INTEGER NOT NULL, config_sha256 TEXT NOT NULL, "
        "config_json TEXT, status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, execution_id TEXT, error TEXT)"
    )


def test_ui_legacy_policy_controls_cannot_invent_execution_identity(tmp_path):
    workspace = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    _ensure_legacy_policy_runs(db)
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
    db = Database(workspace / "research.db")
    _ensure_legacy_policy_runs(db)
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
    assert current["execution"]["config"]["engine"] == "tree"
    assert current["execution"]["config"]["execution_profile"] == "tree_research"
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
    db = Database(workspace / "research.db")
    _ensure_legacy_policy_runs(db)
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
    assert client.post(f"/api/runs/{run_id}/policy-runs/policy-budget-ui/skip-optional").status_code == 410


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
                (
                    f"/api/runs/{run_id}/reopen-triggers/trg-1/confirm",
                    {
                        "actor": "human",
                        "reason": "blocked reopen trigger confirm",
                        "idempotency_key": "ro-trg-confirm",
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


def test_ui_policy_start_accepts_four_tier_defaults_and_sets_tree_v2(tmp_path, monkeypatch):
    from tests.framework.test_p1a_live_ledger import _profile

    workspace = _workspace(tmp_path)
    model = _profile().model_dump(mode="json")
    monkeypatch.setenv(model["credential_env"], "offline-private-credential")
    defaults = {
        "mode": "live",
        "authorization_scope": "research_preparation",
        "preparation": {
            "schema_version": "experiment-preparation/v1",
            "public_sources": True,
            "max_download_bytes": 2_000_000,
            "max_storage_bytes": 2_000_000,
            "max_item_bytes": 100_000,
            "timeout_seconds": 30,
        },
        "fast_extract": model,
        "author_reasoning": model,
        "review_panel": [model, model, model],
        "arbiter": model,
        "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "preparation_ready"},
    }
    app = create_app([workspace], policy_defaults=defaults)
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: None)
    with TestClient(app) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        resp = client.post(
            f"/api/runs/{run_id}/policy-runs/start",
            json={
                "mode": "live",
                "budget_microusd": 1000,
                "execution_profile": "linear_fast",
                "idempotency_key": "start-4tier",
            },
        )
        assert resp.status_code == 202, resp.text
        execution = client.get(f"/api/runs/{run_id}/executions/{resp.json()['execution_id']}").json()
        cfg = execution["config"]
        assert cfg["policy_protocol"] == "tree-pipeline/v2"
        assert cfg["engine"] == "tree"
        assert cfg["execution_profile"] == "linear_fast"
        assert cfg["author_reasoning"]["model"] == model["model"]
        assert cfg["fast_extract"]["model"] == model["model"]
        assert len(cfg["review_panel"]) == 3
        assert cfg["arbiter"]["model"] == model["model"]
        assert cfg["author_model_config"]["model"] == model["model"]
        assert cfg["fast_extract_model_config"]["model"] == model["model"]
        assert len(cfg["review_model_configs"]) == 3
        assert cfg["review_arbiter_model_config"]["model"] == model["model"]


def test_ui_policy_start_and_executions_propagate_round_processing_policy_unmocked(tmp_path):
    import time

    data_root = tmp_path / "ui_round_policy_data"
    data_root.mkdir()
    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        demo_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "ui-round-demo",
                "execution_profile": "linear_fast",
                "idempotency_key": "ui-round-demo",
            },
        )
        assert demo_res.status_code == 200, demo_res.text
        ep_ver = demo_res.json()["execution_profile"]["version_id"]

        qs_res = client.post(
            "/api/quick-start-topic",
            json={
                "topic": "Unmocked Policy Start Processing Policy Propagation",
                "execution_profile_version": ep_ver,
                "auto_start": False,
                "idempotency_key": "ui-round-qs",
            },
        )
        assert qs_res.status_code == 202, qs_res.text
        run_id = qs_res.json()["run_id"]
        wb_state = client.get(f"/api/runs/{run_id}/workbench-state").json()
        round_id = wb_state["round_id"]
        assert round_id

        # 1. POST /executions (kind="policy") without processing_policy succeeds
        exec_res = client.post(
            f"/api/runs/{run_id}/executions",
            json={
                "kind": "policy",
                "parameters": {
                    "mode": "fake",
                    "execution_profile_version": ep_ver,
                    "budget_microusd": 1000,
                    "round_id": round_id,
                    "idempotency_key": "unmocked-exec-round",
                },
            },
        )
        assert exec_res.status_code == 202, exec_res.text
        exec_detail = client.get(f"/api/runs/{run_id}/executions/{exec_res.json()['execution_id']}").json()
        assert exec_detail["config"]["processing_policy"] == "fresh-derived/v1"
        assert exec_detail["config"]["round_id"] == round_id

        # 2. POST /policy-runs/start without processing_policy succeeds
        pol_res = client.post(
            f"/api/runs/{run_id}/policy-runs/start",
            json={
                "mode": "fake",
                "execution_profile_version": ep_ver,
                "budget_microusd": 1000,
                "round_id": round_id,
                "idempotency_key": "unmocked-pol-round",
            },
        )
        assert pol_res.status_code == 202, pol_res.text
        pol_detail = client.get(f"/api/runs/{run_id}/executions/{pol_res.json()['execution_id']}").json()
        assert pol_detail["config"]["processing_policy"] == "fresh-derived/v1"
        assert pol_detail["config"]["round_id"] == round_id

        # 3. Explicitly passing a conflicting processing_policy still returns 422 research_round_policy_conflict
        conflict_pol = client.post(
            f"/api/runs/{run_id}/policy-runs/start",
            json={
                "mode": "fake",
                "execution_profile_version": ep_ver,
                "budget_microusd": 1000,
                "round_id": round_id,
                "processing_policy": "conflicting-policy/v0",
                "idempotency_key": "unmocked-pol-conflict",
            },
        )
        assert conflict_pol.status_code == 422, conflict_pol.text
        assert conflict_pol.json()["detail"]["code"] == "research_round_policy_conflict"

        conflict_exec = client.post(
            f"/api/runs/{run_id}/executions",
            json={
                "kind": "policy",
                "parameters": {
                    "mode": "fake",
                    "execution_profile_version": ep_ver,
                    "budget_microusd": 1000,
                    "round_id": round_id,
                    "processing_policy": "conflicting-policy/v0",
                    "idempotency_key": "unmocked-exec-conflict",
                },
            },
        )
        assert conflict_exec.status_code == 422, conflict_exec.text
        assert conflict_exec.json()["detail"]["code"] == "research_round_policy_conflict"

        # Wait cleanly for background worker threads to finish or stop
        threads = list(app.state.policy_workers.jobs.values())
        deadline = time.monotonic() + 15.0
        while any(t.is_alive() for t in threads) and time.monotonic() < deadline:
            time.sleep(0.05)
        for eid in (exec_res.json()["execution_id"], pol_res.json()["execution_id"]):
            if not any(t.is_alive() for t in threads):
                break
            ex_view = client.get(f"/api/runs/{run_id}/executions/{eid}").json()
            if ex_view["status"] not in {"completed", "failed", "stopped"}:
                client.post(
                    f"/api/runs/{run_id}/executions/{eid}/controls",
                    json={
                        "action": "stop",
                        "expected_control_revision": ex_view["control_revision"],
                        "idempotency_key": f"stop-{eid}",
                        "actor": "test",
                        "reason": "Clean shutdown after unmocked verification",
                    },
                )
        for t in threads:
            t.join(timeout=10.0)
        assert not any(t.is_alive() for t in threads)
