from __future__ import annotations

import hashlib
import sqlite3

from fastapi.testclient import TestClient

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.ui.server import create_app
from tests.framework.test_execution_operations import _prepare, _raw
from tests.framework.test_research_api import _legacy
from tests.framework.test_p1a_live_ledger import _profile


def test_empty_workbench_uses_only_an_explicit_data_root(tmp_path):
    data_root = tmp_path / "personal-data"
    client = TestClient(create_app([], data_root=data_root))
    assert client.get("/api/workbench").json()["can_create_topic"]
    assert client.get("/api/runs").json() == {"runs": []}
    assert client.get("/api/model-profiles").status_code == 200
    assert not data_root.exists()
    created = client.post("/api/topics", data={"topic": "具体条件下的比较研究", "mode": "scout"})
    assert created.status_code == 200, created.text
    run = created.json()["run_id"]
    assert len(client.get("/api/runs").json()["runs"]) == 1
    assert (data_root / "topics").is_dir()
    assert client.get(f"/api/runs/{run}/research-state").status_code == 200
    assert client.get(f"/api/runs/{run}/workbench-state").json()["requires_live_mode"] is True
    assert client.post(f"/api/runs/{run}/policy-runs/start", json={"mode": "fake", "budget_microusd": 1000,
        "idempotency_key": "do-not-run-a-fixture-for-research"}).status_code == 422
    reopened = TestClient(create_app([], data_root=data_root))
    assert reopened.get("/api/runs").json()["runs"][0]["run_id"] == run
    assert reopened.get("/").status_code == 200


def test_mounted_workspace_does_not_invent_a_write_root(tmp_path):
    mounted = _legacy(tmp_path)
    client = TestClient(create_app([mounted]))
    assert not client.get("/api/workbench").json()["can_create_topic"]
    assert client.post("/api/topics", data={"topic": "A scoped new topic", "mode": "scout"}).status_code == 422
    assert not (mounted.parent / "topics").exists()


def test_reading_uninitialized_legacy_workspace_never_creates_metadata(tmp_path):
    mounted = tmp_path / "legacy"
    mounted.mkdir()
    path = mounted / "research.db"
    sqlite3.connect(path).close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    client = TestClient(create_app([mounted]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    for suffix in ("research-state", "workbench-state"):
        response = client.get(f"/api/runs/{run}/{suffix}")
        assert response.status_code == 200, response.text
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_financial_pagination_keeps_full_filter_totals_and_holds(tmp_path):
    mounted = _legacy(tmp_path)
    db = Database(mounted / "research.db")
    with execution_scope(db, kind="fixture", budget_microusd=1_000_000) as execution:
        operations, prepared = _prepare(db, identity="op-page-1", job="job-page-1")
        operations.claim("op-page-1")
        operations.capture_raw("op-page-1", 1, _raw(prepared))
        operations.process_saved("op-page-1")
        operations2, prepared2 = _prepare(db, identity="op-page-2", job="job-page-2")
        operations2.claim("op-page-2")
        operations2.capture_raw("op-page-2", 1, _raw(prepared2, usage=False))
        operations2.process_saved("op-page-2")
    runtime = RuntimeService(db.conn)
    expected = runtime.budget("run:" + execution["execution_id"])
    client = TestClient(create_app([mounted]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run}"
    first = client.get(prefix + "/operations", params={"execution_id": execution["execution_id"], "limit": 1}).json()
    second = client.get(prefix + "/operations", params={"execution_id": execution["execution_id"], "limit": 1, "cursor": first["next_cursor"]}).json()
    assert first["total"] == second["total"] == 2
    assert first["aggregate_cost_microusd"] == second["aggregate_cost_microusd"] == expected["settled_cost_microusd"]
    assert first["aggregate_hold_microusd"] == second["aggregate_hold_microusd"] == expected["outstanding_hold_microusd"]
    assert first["operations"][0]["operation_id"] != second["operations"][0]["operation_id"]
    assert second["next_cursor"] is None
    budget = client.get(prefix + "/budget").json()
    assert budget["unknown_hold_microusd"] == expected["unknown_hold_microusd"] > 0
    assert budget["outstanding_hold_microusd"] == budget["inflight_hold_microusd"] + budget["unknown_hold_microusd"]
    assert budget["scopes"] and budget["grants"]
    assert client.get(prefix + "/operations", params={"limit": 0}).status_code == 422
    assert client.get(prefix + "/operations", params={"cursor": -1}).status_code == 422
    db.close()


def test_policy_start_freezes_the_selected_profile_and_rejects_idempotency_conflicts(tmp_path, monkeypatch):
    mounted = _legacy(tmp_path)
    app = create_app([mounted], data_root=tmp_path / "personal-data")
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: None)
    model = _profile().model_dump(mode="json")
    monkeypatch.setenv(model["credential_env"], "offline-private-credential")
    store = app.state.profile_store
    first_model = store.save_model(model["profile_id"], model, expected_version=None, idempotency_key="first-model")
    roles = {name: first_model["version_id"] for name in ("policy_model_config", "audit_model_config")}
    profile = store.save_execution("research", {"mode": "live", "roles": roles, "settings": {}},
                                   expected_version=None, idempotency_key="first-execution-profile")
    client = TestClient(app)
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    url = f"/api/runs/{run}/policy-runs/start"
    command = {"mode": "live", "budget_microusd": 1000,
               "execution_profile_version": profile["version_id"], "idempotency_key": "start-once"}
    first = client.post(url, json=command)
    assert first.status_code == 202, first.text
    assert client.post(url, json=command).json() == first.json()
    execution_id = first.json()["execution_id"]
    frozen = client.get(f"/api/runs/{run}/executions/{execution_id}").json()["config"]
    assert frozen["policy_model_config"]["model"] == model["model"]
    assert frozen["policy_protocol"] == "tree-pipeline/v2"
    assert frozen["engine"] == "tree"
    assert frozen["execution_profile"] == "tree_research"
    assert "max_steps" not in frozen and "auto_continue" not in frozen
    newer_model = store.save_model(model["profile_id"], {**model, "model": "different-configured-model"},
                                  expected_version=first_model["version_id"], idempotency_key="new-model")
    newer_roles = {name: newer_model["version_id"] for name in roles}
    newer_profile = store.save_execution("research", {"mode": "live", "roles": newer_roles, "settings": {}},
        expected_version=profile["version_id"], idempotency_key="new-execution-profile")
    assert client.post(url, json={**command, "execution_profile_version": newer_profile["version_id"]}).status_code == 409
    assert client.post(url, json={**command, "idempotency_key": "mode-conflict", "mode": "fake"}).status_code == 422
    assert client.get(f"/api/runs/{run}/executions/{execution_id}").json()["config"] == frozen
    assert "offline-private-credential" not in str(frozen)


def test_review_configured_reads_four_tier_and_legacy_defaults(tmp_path, monkeypatch):
    from edara.framework.ui.workbench_api import _review_configured

    mounted = _legacy(tmp_path)
    model = _profile().model_dump(mode="json")
    monkeypatch.setenv(model["credential_env"], "offline-private-credential")
    app_4tier = create_app(
        [mounted],
        policy_defaults={
            "fast_extract": model,
            "author_reasoning": model,
            "review_panel": [model, model, model],
            "arbiter": model,
        },
    )
    ready_4tier = _review_configured(app_4tier)
    assert ready_4tier == {"idea": True, "method": True, "proposal": True, "legacy": True}

    app_legacy = create_app(
        [mounted],
        policy_defaults={
            "review_model_configs": [model, model, model],
            "review_arbiter_model_config": model,
        },
    )
    ready_legacy = _review_configured(app_legacy)
    assert ready_legacy == {"idea": True, "method": True, "proposal": True, "legacy": True}

