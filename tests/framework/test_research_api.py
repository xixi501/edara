from __future__ import annotations

import hashlib
import sqlite3
import threading
import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.p1a.db import Database
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.service import ResearchService
from edara.framework.ui.server import create_app


def _legacy(tmp_path):
    workspace = tmp_path / "legacy"
    db = Database(workspace / "research.db")
    db.meta_set("audit_fixture", "unchanged")
    db.close()
    return workspace


def _schema(path):
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()


def _workspace(tmp_path):
    workspace = _legacy(tmp_path)
    db = Database(workspace / "research.db")
    RuntimeService(db.conn).initialize()
    OperationService(db.conn).initialize()
    service = ResearchService(db.conn)
    service.initialize()
    db.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
               "VALUES(?,?,?,?,?,?,?,?)", ("paper", "Fixture source", "fixture", "a" * 64,
                                           "fixture", "fake", "parsed", "now"))
    db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
               "VALUES(?,?,?,?,?,?,?)", ("section", "paper", 1, "Results", "Controlled result.", "b" * 64, "now"))
    db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,"
               "review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("evidence", "paper", "section", "statement", "A controlled result.", "{}",
                "Controlled result.", "admitted", "accepted", "now"))
    gap_data = {
        "gap_id": "gap",
        "motif": "boundary_gap",
        "claim": "The boundary is unknown.",
        "evidence_ids": ["evidence"],
        "mechanism_ids": [],
        "conditions": [],
        "reason": "Test its boundary.",
    }
    db.execute(
        "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
        ("material:gap:gap", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "gap", "data": gap_data}), "now"),
    )
    db.conn.commit()
    contract = service.register_contract({"topic": "Generic boundary study", "rq_ids": ["rq-1"],
                                          "research_questions": ["When does the effect hold?"]})
    db.close()
    request = {"artifact_id": "idea", "kind": "idea", "expected_head": None,
               "topic_contract_version": contract["version_id"], "idempotency_key": "create-idea",
               "reason": "Create a prospective idea", "execution_context": {"source": "human", "actor": "author"},
               "payload": {"title": "Boundary comparison", "gap_id": "gap", "operator": "boundary_test",
                           "mechanism": "Compare the mechanism across controlled conditions.",
                           "prediction": "The effect changes at the boundary.",
                           "falsifier": "The effect remains unchanged across conditions.",
                           "evidence_ids": ["evidence"], "rq_ids": ["rq-1"]}}
    return workspace, request


def _review_request(version):
    return {"version_id": version["version_id"], "expected_head": version["version_id"],
            "expected_topic_contract_version": version["topic_contract_version"],
            "idempotency_key": "review-idea", "mode": "fake",
            "execution_context": {"source": "human", "actor": "requester"}}


def test_restore_preview_is_read_only_and_apply_requires_current_seal(tmp_path):
    workspace, command = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run_id}"
    first = client.post(prefix + "/artifacts/idea/versions", json=command).json()
    revised = {**command, "expected_head": first["version_id"], "idempotency_key": "revise",
               "payload": {**command["payload"], "prediction": "A revised predicted observation."}}
    second = client.post(prefix + "/artifacts/idea/versions", json=revised).json()
    request = {"source_version_id": first["version_id"], "expected_head": second["version_id"],
               "topic_contract_version": command["topic_contract_version"], "reason": "Restore the earlier design"}
    path = workspace / "research.db"
    before, schema = hashlib.sha256(path.read_bytes()).hexdigest(), _schema(path)
    plan = client.post(prefix + "/versions/restore/preview", json=request)
    assert plan.status_code == 200, plan.text
    assert plan.json()["applicable"]
    client.get(prefix + "/artifacts/idea/versions")
    context = {"source": "human", "actor": "editor"}
    assert client.post(prefix + "/versions/restore", json={**request, "idempotency_key": "unsealed",
                      "execution_context": context}).status_code == 422
    assert _schema(path) == schema
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    third = client.post(prefix + "/artifacts/idea/versions", json={**revised,
        "expected_head": second["version_id"], "idempotency_key": "revise-again",
        "payload": {**command["payload"], "prediction": "Another prospective observation."}}).json()
    apply = {"preview": plan.json(), "idempotency_key": "restore-stale", "execution_context": context}
    assert client.post(prefix + "/versions/restore", json=apply).status_code == 409
    fresh = client.post(prefix + "/versions/restore/preview", json={**request, "expected_head": third["version_id"]}).json()
    apply = {**apply, "preview": fresh, "idempotency_key": "restore-current"}
    restored = client.post(prefix + "/versions/restore", json=apply)
    assert restored.status_code == 200, restored.text
    assert restored.json()["revision_number"] == 4
    assert restored.json()["payload"] == first["payload"]
    assert client.post(prefix + "/versions/restore", json=apply).json() == restored.json()
    assert client.get(prefix + "/eligibility", params={"version_id": restored.json()["version_id"]}).json()["qualification"] == "undetermined"
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='fake_call'").fetchone()[0] == 0


@pytest.mark.parametrize("context", [
    {"source": "policy", "actor": "pretend-policy", "policy_run_id": "run", "policy_step_id": "step"},
    {"source": "human", "actor": "requester", "job_id": "another-operation"},
])
def test_http_cannot_forge_internal_operation_origin(tmp_path, context):
    workspace, request = _workspace(tmp_path)
    request["execution_context"] = context
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run_id}/artifacts/idea/versions", json=request)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "execution_context_invalid"
    with sqlite3.connect(workspace / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_versions").fetchone()[0] == 0


def _wait_job(client, prefix, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"{prefix}/jobs/{job_id}")
        assert response.status_code == 200
        job = response.json()
        if job["status"] in {"done", "failed", "blocked"}:
            return job
        time.sleep(0.02)
    raise AssertionError("Research review did not reach a terminal job state")


def test_research_reads_do_not_initialize_legacy_workspace(tmp_path):
    workspace = _legacy(tmp_path)
    database = workspace / "research.db"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    schema = _schema(database)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    state = client.get(f"/api/runs/{run_id}/research-state")
    assert state.status_code == 200
    assert state.json()["legacy_unbound"] is True
    assert state.json()["artifacts"] == []
    assert client.get(f"/api/runs/{run_id}/artifacts/missing/versions").json()["versions"] == []
    assert client.get(f"/api/runs/{run_id}/jobs/missing").status_code == 404
    assert _schema(database) == schema
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_research_invalid_command_does_not_initialize_legacy_workspace(tmp_path):
    workspace = _legacy(tmp_path)
    database = workspace / "research.db"
    schema = _schema(database)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    assert client.post(f"/api/runs/{run_id}/artifacts/example/versions", json={}).status_code == 422
    assert client.post(f"/api/runs/{run_id}/promotions", json={}).status_code == 422
    assert client.post(f"/api/runs/{run_id}/reviews", json={
        "version_id": "version", "expected_head": "version",
        "expected_topic_contract_version": "contract", "idempotency_key": "review",
        "execution_context": {"source": "human", "actor": "reviewer"},
    }).status_code == 422
    mismatch = client.post(f"/api/runs/{run_id}/artifacts/example/versions", json={
        "artifact_id": "different", "kind": "idea", "payload": {}, "expected_head": None,
        "topic_contract_version": "contract", "idempotency_key": "version", "reason": "new version",
        "execution_context": {"source": "human", "actor": "reviewer"},
    })
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "conflict"
    assert _schema(database) == schema


def test_http_cannot_supply_internal_execution_identity(tmp_path):
    workspace, command = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    response = client.post(f"/api/runs/{run}/artifacts/idea/versions", json={
        **command, "execution_context": {"source": "human", "actor": "user", "execution_id": "forged-internal-root"}})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "execution_context_invalid"


def test_research_commands_share_eligibility_and_are_idempotent(tmp_path):
    workspace, command = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run_id}"
    response = client.post(f"{prefix}/artifacts/idea/versions", json=command)
    assert response.status_code == 200, response.text
    version = response.json()
    assert client.post(f"{prefix}/artifacts/idea/versions", json=command).json() == version
    changed = {**command, "payload": {**command["payload"], "prediction": "A different prediction."}}
    assert client.post(f"{prefix}/artifacts/idea/versions", json=changed).status_code == 409
    assert client.get(f"{prefix}/eligibility", params={"version_id": version["version_id"]}).json()["qualification"] == "undetermined"

    review = client.post(f"{prefix}/reviews", json=_review_request(version))
    assert review.status_code == 202, review.text
    bundle = review.json()
    assert _wait_job(client, prefix, bundle["job_id"])["status"] == "done"
    eligibility = client.get(f"{prefix}/eligibility", params={"version_id": version["version_id"]}).json()
    assert eligibility["qualification"] == "eligible"
    detail = client.get(f"{prefix}/reviews/{bundle['bundle_id']}").json()
    assert len(detail["attempts"]) == 3
    assert client.post(f"{prefix}/reviews", json=_review_request(version)).json()["bundle_id"] == bundle["bundle_id"]
    assert len(client.get(f"{prefix}/reviews/{bundle['bundle_id']}").json()["attempts"]) == 3

    promotion = {"candidate_version_id": version["version_id"], "expected_candidate_head": version["version_id"],
                 "expected_topic_contract_version": version["topic_contract_version"], "expected_selection_revision": 0,
                 "review_bundle_id": bundle["bundle_id"], "binding_fingerprint": eligibility["binding_fingerprint"],
                 "idempotency_key": "select-idea", "reason": "Select the reviewed candidate",
                 "execution_context": {"source": "human", "actor": "selector"}}
    selected = client.post(f"{prefix}/promotions", json=promotion)
    assert selected.status_code == 200, selected.text
    assert client.post(f"{prefix}/promotions", json=promotion).json() == selected.json()
    state = client.get(f"{prefix}/research-state").json()
    assert state["current_selection"]["version_id"] == version["version_id"]
    assert state["candidates"][0]["eligibility"] == eligibility
    stale = {**command, "idempotency_key": "stale-version", "payload": changed["payload"]}
    assert client.post(f"{prefix}/artifacts/idea/versions", json=stale).status_code == 409


def test_async_review_uses_new_connections_and_persists_factory_failure(tmp_path):
    workspace, command = _workspace(tmp_path)
    seen = []

    def factory(path, db, *, mode, budget_microusd):
        seen.append((threading.get_ident(), db.conn))
        if len(seen) > 1:
            raise FrameworkError("fixture_start_failed", "Worker profile failed to load")
        return fake_reviewers(db), None

    client = TestClient(create_app([workspace], research_review_factory=factory))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run_id}"
    version = client.post(f"{prefix}/artifacts/idea/versions", json=command).json()
    response = client.post(f"{prefix}/reviews", json=_review_request(version))
    assert response.status_code == 202, response.text
    job = _wait_job(client, prefix, response.json()["job_id"])
    assert job["status"] == "failed"
    assert "fixture_start_failed" in job["error"]
    assert len(seen) == 2
    assert seen[0][0] != seen[1][0]
    assert seen[0][1] is not seen[1][1]
    eligibility = client.get(f"{prefix}/eligibility", params={"version_id": version["version_id"]}).json()
    assert eligibility["qualification"] == "undetermined"
    assert client.get(f"{prefix}/reviews/{response.json()['bundle_id']}").json()["attempts"] == []


def test_review_configuration_and_live_workspace_do_not_fall_back_to_fake(tmp_path):
    workspace, command = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run_id}"
    version = client.post(f"{prefix}/artifacts/idea/versions", json=command).json()
    live = client.post(f"{prefix}/reviews", json={**_review_request(version), "mode": "live", "budget_microusd": 1000})
    assert live.status_code == 422
    assert live.json()["detail"]["code"] == "review_config_required"
    with sqlite3.connect(workspace / "research.db") as conn:
        conn.execute("UPDATE papers SET mode='live'")
    fake = client.post(f"{prefix}/reviews", json=_review_request(version))
    assert fake.status_code == 422
    assert fake.json()["detail"]["code"] == "mode_mismatch"
    with sqlite3.connect(workspace / "research.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='fake_call'").fetchone()[0] == 0


def test_ui_cli_preserves_review_profile_list(tmp_path, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from edara.framework.ui import cli, server

    captured = {}
    monkeypatch.setattr(server, "create_app", lambda workspaces, policy_defaults, data_root=None, **kwargs: captured.update(
        workspaces=workspaces, defaults=policy_defaults, data_root=data_root, **kwargs) or object())
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
    args = ["--workspace", str(tmp_path)]
    profiles = [str(tmp_path / f"review-{index}.json") for index in range(3)]
    for path in profiles:
        args.extend(["--review-model-config", path])
    arbiter = str(tmp_path / "arbiter.json")
    assert cli.main([*args, "--review-arbiter-model-config", arbiter]) == 0
    assert captured["defaults"]["review_model_configs"] == profiles
    assert captured["defaults"]["review_arbiter_model_config"] == arbiter
