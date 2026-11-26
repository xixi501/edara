from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.ui.profile_api import register_profile_routes
from edara.framework.ui.profiles import ProfileStore
from tests.framework.test_p1a_live_ledger import _profile


def _payload(identity="primary"):
    return {**_profile().model_dump(mode="json"), "profile_id": identity, "credential_env": "EDARA_PROFILE_TEST_CREDENTIAL"}


def _client(store):
    app = FastAPI()
    register_profile_routes(app, store)
    return TestClient(app)


def _model(store, identity="primary"):
    return store.save_model(identity, _payload(identity), expected_version=None, idempotency_key="create:" + identity)


def test_profile_reads_and_validation_do_not_create_storage(tmp_path, monkeypatch):
    root = tmp_path / "not-created"
    store = ProfileStore(root)
    client = _client(store)
    assert client.get("/api/model-profiles").json() == {"profiles": [], "writable": True}
    assert client.get("/api/execution-profiles").json()["profiles"] == []
    assert client.post("/api/model-profiles/validate", json={"payload": _payload()}).json()["valid"]
    assert client.post("/api/execution-profiles/validate", json={"payload": {"mode": "fake"}}).json()["valid"]
    assert not root.exists()
    absent = _client(ProfileStore(None))
    assert absent.get("/api/model-profiles").json()["writable"] is False
    response = absent.post("/api/model-profiles", json={"profile_id": "primary", "payload": _payload(),
                           "expected_version": None, "idempotency_key": "no-root"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "no_data_root"


def test_profile_validation_never_exposes_credentials(tmp_path, monkeypatch):
    secret = "fixture-secret-must-never-appear-in-a-profile-response"
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", secret)
    queried = []
    original_getenv = os.getenv
    class EnvironmentGuard:
        def getenv(self, name, default=None):
            queried.append(name)
            assert name == "EDARA_PROFILE_TEST_CREDENTIAL"
            return original_getenv(name, default)

        def __getattr__(self, name):
            assert name != "environ", "Validation must never enumerate environment variables"
            return getattr(os, name)
    monkeypatch.setattr("edara.framework.ui.profiles.os", EnvironmentGuard())
    from edara.framework.providers import live
    async def no_network(*args, **kwargs):
        pytest.fail("Static profile validation cannot make a provider request")
    monkeypatch.setattr(live, "send_raw", no_network)
    store = ProfileStore(tmp_path)
    client = _client(store)
    result = client.post("/api/model-profiles/validate", json={"payload": _payload()})
    assert result.status_code == 200
    assert result.json()["credential"] == {"configured": True}
    assert result.json()["network_checked"] is False
    assert secret not in result.text and queried
    saved = client.post("/api/model-profiles", json={"profile_id": "primary", "payload": _payload(),
                        "expected_version": None, "idempotency_key": "safe-save"})
    assert saved.status_code == 200 and secret not in saved.text
    for payload in ({**_payload(), "api_key": secret}, {**_payload(), "parameters": {"authorization": secret}}):
        invalid = client.post("/api/model-profiles/validate", json={"payload": payload})
        assert not invalid.json()["valid"] and secret not in invalid.text
    rejected = client.post("/api/model-profiles", json={"profile_id": "primary", "payload": _payload(),
        "expected_version": None, "idempotency_key": "bad", "api_key": secret})
    assert rejected.status_code == 422 and secret not in rejected.text
    assert all(secret not in path.read_text(encoding="utf-8") for path in (tmp_path / ".workbench").rglob("*.json"))


def test_profile_writes_are_idempotent_cas_bound_and_content_deduplicated(tmp_path):
    store = ProfileStore(tmp_path)
    first = _model(store)
    assert _model(store) == first
    repeated = store.save_model("primary", _payload(), expected_version=first["version_id"], idempotency_key="same-content")
    assert repeated["version_id"] == first["version_id"]
    assert len(list((tmp_path / ".workbench" / "model-profiles").glob("*.json"))) == 1
    changed = {**_payload(), "parameters": {"temperature": 0.2}}
    second = store.save_model("primary", changed, expected_version=first["version_id"], idempotency_key="edit")
    assert second["version_id"] != first["version_id"]
    assert next(value for value in store.list_models() if value["version_id"] == first["version_id"])["payload"] == first["payload"]
    with pytest.raises(FrameworkError) as stale:
        store.save_model("primary", _payload(), expected_version=first["version_id"], idempotency_key="stale")
    assert stale.value.code == "stale_snapshot"
    with pytest.raises(FrameworkError) as conflict:
        store.save_model("primary", changed, expected_version=None, idempotency_key="create:primary")
    assert conflict.value.code == "idempotency_conflict"


def test_two_concurrent_profile_edits_cannot_both_win_same_head(tmp_path):
    first = _model(ProfileStore(tmp_path))
    barrier = threading.Barrier(2)
    def edit(index):
        store = ProfileStore(tmp_path)
        barrier.wait()
        try:
            return store.save_model("primary", {**_payload(), "parameters": {"temperature": index / 10}},
                                    expected_version=first["version_id"], idempotency_key=f"concurrent:{index}")["version_id"]
        except FrameworkError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(edit, (1, 2)))
    assert results.count("stale_snapshot") == 1
    values = ProfileStore(tmp_path).list_models()
    assert len(values) == 2 and sum(value["current"] for value in values) == 1


def test_interrupted_index_publish_exposes_no_uncommitted_version(tmp_path, monkeypatch):
    from edara.framework.ui import profiles
    store = ProfileStore(tmp_path)
    first = _model(store)
    actual_publish = profiles._publish
    def interrupted(path, raw, *, replace=False):
        if replace:
            raise OSError("Fixture crash before atomic index publication")
        return actual_publish(path, raw, replace=replace)
    changed = {**_payload(), "parameters": {"temperature": 0.4}}
    with monkeypatch.context() as interruption:
        interruption.setattr(profiles, "_publish", interrupted)
        with pytest.raises(OSError, match="Fixture crash"):
            store.save_model("primary", changed, expected_version=first["version_id"], idempotency_key="interrupted")
    assert [value["version_id"] for value in store.list_models()] == [first["version_id"]]
    saved = store.save_model("primary", changed, expected_version=first["version_id"], idempotency_key="interrupted")
    assert saved["current"] and len(store.list_models()) == 2
    assert len(list((tmp_path / ".workbench" / "model-profiles").glob("*.json"))) == 2


def test_execution_roles_reference_frozen_versions_and_keep_old_configs(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "fixture-configured")
    store = ProfileStore(tmp_path)
    model = _model(store)
    payload = {"mode": "live", "roles": {"policy_model_config": model["version_id"], "audit_model_config": model["version_id"]}}
    saved = store.save_execution("research", payload, expected_version=None, idempotency_key="execution")
    assert saved["validation"]["purposes"]["policy"]["ready"]
    assert not saved["validation"]["purposes"]["review"]["ready"]
    old_config = store.resolve_execution(saved["version_id"], purpose="policy")
    updated_model = store.save_model("primary", {**_payload(), "parameters": {"temperature": 0.3}},
        expected_version=model["version_id"], idempotency_key="new-model")
    updated_payload = {"mode": "live", "roles": {"policy_model_config": updated_model["version_id"], "audit_model_config": updated_model["version_id"]}}
    store.save_execution("research", updated_payload, expected_version=saved["version_id"], idempotency_key="new-execution")
    assert store.resolve_execution(saved["version_id"], purpose="policy") == old_config
    assert old_config["policy_model_config"] == model["payload"]
    assert old_config["runtime_config_schema"] == "execution-config/v1"
    old_config["policy_model_config"]["parameters"]["temperature"] = 99
    assert "temperature" not in store.resolve_execution(saved["version_id"])["policy_model_config"]["parameters"]
    with pytest.raises(FrameworkError) as missing:
        store.resolve_execution(saved["version_id"], purpose="review")
    assert missing.value.code == "profile_not_ready"


def test_review_configuration_is_explicit_complete_and_cannot_load_caller_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "fixture-configured")
    store = ProfileStore(tmp_path)
    model = _model(store)
    for roles in ({"review_model_configs": [model["version_id"]] * 2, "review_arbiter_model_config": model["version_id"]},
                  {"policy_model_config": str(tmp_path / "arbitrary.json")}, {"job_id": "forged"}):
        assert not store.validate_execution({"mode": "live", "roles": roles})["valid"]
    single = {"mode": "live", "roles": {"review_model_configs": [model["version_id"]]}}
    assert store.validate_execution(single, purpose="review_idea")["ready"]
    assert store.validate_execution(single, purpose="review_method")["ready"]
    assert not store.validate_execution(single, purpose="review_proposal")["ready"]
    assert not store.validate_execution(single, purpose="review_legacy")["ready"]
    three = {"mode": "live", "roles": {"review_model_configs": [model["version_id"]] * 3}}
    assert store.validate_execution(three, purpose="review_proposal")["ready"]
    roles = {"review_model_configs": [model["version_id"]] * 3, "review_arbiter_model_config": model["version_id"]}
    saved = store.save_execution("review-only", {"mode": "live", "roles": roles}, expected_version=None, idempotency_key="review")
    config = store.resolve_execution(saved["version_id"], purpose="review")
    assert len(config["review_model_configs"]) == 3
    assert config["review_arbiter_model_config"] == model["payload"]
    assert not saved["validation"]["purposes"]["policy"]["ready"]


def test_profile_validation_rejects_embedded_url_credentials_without_echo(tmp_path):
    secret = "fixture-url-password"
    payload = {**_payload(), "base_url": f"https://user:{secret}@example.invalid"}
    response = _client(ProfileStore(tmp_path)).post("/api/model-profiles/validate", json={"payload": payload})
    assert not response.json()["valid"] and secret not in response.text
    assert not (tmp_path / ".workbench").exists()


def test_ui_cli_defaults_to_local_workspaces_or_accepts_explicit_flags(tmp_path, monkeypatch):
    from edara.framework.ui.cli import main, _parser
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDARA_DATA_ROOT", raising=False)
    captured = {}
    monkeypatch.setattr("uvicorn.run", lambda app, host, port, log_level: captured.update(data_root=app.state.data_root))
    assert main([]) == 0
    assert captured["data_root"] == (tmp_path / "workspaces").resolve()
    assert _parser().parse_args(["--data-root", "explicit-root"]).workspace is None
    assert _parser().parse_args(["--workspace", "existing-topic"]).data_root is None


def test_canonical_four_tier_execution_profiles_and_api_v2_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "fixture-configured")
    store = ProfileStore(tmp_path)
    client = _client(store)

    author_m = store.save_model(
        "author-m",
        {**_payload("author-m"), "model_family": "deepseek", "model": "deepseek-reasoner"},
        expected_version=None,
        idempotency_key="m-author",
    )
    fast_m = store.save_model(
        "fast-m",
        {**_payload("fast-m"), "model_family": "deepseek", "model": "deepseek-fast"},
        expected_version=None,
        idempotency_key="m-fast",
    )
    rev1_m = store.save_model(
        "rev1-m",
        {**_payload("rev1-m"), "model_family": "glm", "model": "glm-rev"},
        expected_version=None,
        idempotency_key="m-rev1",
    )
    rev2_m = store.save_model(
        "rev2-m",
        {**_payload("rev2-m"), "model_family": "qwen", "model": "qwen-rev"},
        expected_version=None,
        idempotency_key="m-rev2",
    )
    rev3_m = store.save_model(
        "rev3-m",
        {**_payload("rev3-m"), "model_family": "minimax", "model": "minimax-rev"},
        expected_version=None,
        idempotency_key="m-rev3",
    )
    arbiter_m = store.save_model(
        "arbiter-m",
        {**_payload("arbiter-m"), "model_family": "glm", "model": "glm-arbiter"},
        expected_version=None,
        idempotency_key="m-arbiter",
    )

    list_resp = client.get("/api/execution-profiles")
    assert list_resp.status_code == 200
    list_body = list_resp.json()
    assert list_body["schema"] == "execution-config/v2"
    assert list_body["tiers"] == ["fast_extract", "author_reasoning", "review_panel", "arbiter"]

    payload = {
        "mode": "live",
        "execution_profile": "tree_research",
        "authorization_scope": "research_plan",
        "research_tree": {
            "protocol": "tree-pipeline/v2",
            "execution_profile": "tree_research",
            "completion_target": "plan_reviewed",
        },
        "roles": {
            "fast_extract": fast_m["version_id"],
            "author_reasoning": author_m["version_id"],
            "review_panel": [rev1_m["version_id"], rev2_m["version_id"], rev3_m["version_id"]],
            "arbiter": arbiter_m["version_id"],
        },
    }
    val_resp = client.post("/api/execution-profiles/validate", json={"payload": payload, "purpose": "policy"})
    assert val_resp.status_code == 200
    val_body = val_resp.json()
    assert val_body["schema"] == "execution-config/v2"
    assert val_body["tiers"] == ["fast_extract", "author_reasoning", "review_panel", "arbiter"]
    assert "roles" in val_body and "purposes" in val_body
    assert val_body["valid"] is True and val_body["ready"] is True
    assert val_body["purposes"]["tree_pipeline"]["ready"] is True
    assert val_body["purposes"]["review_proposal"]["ready"] is True
    assert val_body["purposes"]["review_legacy"]["ready"] is True

    save_resp = client.post(
        "/api/execution-profiles",
        json={"profile_id": "v2-four-tier", "payload": payload, "expected_version": None, "idempotency_key": "ep-4tier"},
    )
    assert save_resp.status_code == 200
    saved = save_resp.json()
    assert saved["schema"] == "execution-config/v2"

    resolved = store.resolve_execution(saved["version_id"], purpose="policy")
    assert resolved["policy_protocol"] == "tree-pipeline/v2"
    assert resolved["execution_profile"] == "tree_research"
    assert resolved["fast_extract"]["model"] == "deepseek-fast"
    assert resolved["author_reasoning"]["model"] == "deepseek-reasoner"
    assert [s["model"] for s in resolved["review_panel"]] == ["glm-rev", "qwen-rev", "minimax-rev"]
    assert resolved["arbiter"]["model"] == "glm-arbiter"
    assert resolved["author_model_config"]["model"] == "deepseek-reasoner"
    assert resolved["fast_extract_model_config"]["model"] == "deepseek-fast"
    assert resolved["p2_model_config"]["model"] == "deepseek-reasoner"
    assert resolved["p3_editor_model_config"]["model"] == "deepseek-reasoner"
    assert resolved["experiment_plan_model_config"]["model"] == "deepseek-reasoner"
    assert resolved["policy_model_config"]["model"] == "deepseek-reasoner"
    assert [s["model"] for s in resolved["review_model_configs"]] == ["glm-rev", "qwen-rev", "minimax-rev"]
    assert resolved["review_arbiter_model_config"]["model"] == "glm-arbiter"
    for exp_key in (
        "implementation_model_config",
        "reference_analyst_model_config",
        "implementation_verifier_model_config",
        "result_assessment_model_config",
        "study_synthesis_model_config",
    ):
        assert exp_key not in resolved

    # Non-research_plan scope emits synchronized experiment role aliases too
    full_payload = {
        "mode": "live",
        "execution_profile": "rsi_closed_loop",
        "roles": payload["roles"],
    }
    full_saved = store.save_execution("v2-full", full_payload, expected_version=None, idempotency_key="ep-full")
    full_resolved = store.resolve_execution(full_saved["version_id"], purpose="policy")
    assert full_resolved["policy_protocol"] == "tree-pipeline/v2"
    assert full_resolved["execution_profile"] == "rsi_closed_loop"
    assert full_resolved["implementation_model_config"]["model"] == "deepseek-reasoner"
    assert full_resolved["reference_analyst_model_config"]["model"] == "deepseek-fast"
    assert full_resolved["implementation_verifier_model_config"]["model"] == "deepseek-fast"

    # Validation constraints: arbiter without review_panel, 2-slot panel, invalid execution_profile
    assert not store.validate_execution({"mode": "live", "roles": {"arbiter": arbiter_m["version_id"]}})["valid"]
    assert not store.validate_execution({"mode": "live", "roles": {"review_panel": [rev1_m["version_id"]] * 2}})["valid"]
    assert not store.validate_execution({"mode": "fake", "execution_profile": "invalid_profile"})["valid"]


def test_resolve_legacy_roles_precedence_and_phase2_aliases():
    from edara.framework.ui.profiles import resolve_legacy_roles

    # 1. Legacy 19+2 and Phase 2 intermediate keys map cleanly
    legacy_mapped = resolve_legacy_roles({
        "p2_model_config": "p2-id",
        "coverage_model_config": "cov-id",
        "review_model_configs": ["r1", "r2", "r3"],
        "standby_review_model_configs": ["sr1"],
        "review_arbiter_model_config": "arb-id",
    })
    assert legacy_mapped == {
        "fast_extract": "cov-id",
        "author_reasoning": "p2-id",
        "review_panel": ["r1", "r2", "r3"],
        "standby_review_panel": ["sr1"],
        "arbiter": "arb-id",
    }

    phase2_mapped = resolve_legacy_roles({
        "fast_extract_model_config": "fe-id",
        "author_model_config": "au-id",
        "alignment_model_configs": ["a1", "a2", "a3"],
        "alignment_arbiter_model_config": "aa-id",
    })
    assert phase2_mapped == {
        "fast_extract": "fe-id",
        "author_reasoning": "au-id",
        "review_panel": ["a1", "a2", "a3"],
        "arbiter": "aa-id",
    }

    # 2. Canonical 4-tier keys ALWAYS override legacy keys when both are present
    overridden = resolve_legacy_roles({
        "fast_extract": "canon-fast",
        "fast_extract_model_config": "legacy-fast",
        "author_reasoning": "canon-author",
        "p2_model_config": "legacy-author",
        "review_panel": ["canon-r1"],
        "review_model_configs": ["legacy-r1", "legacy-r2", "legacy-r3"],
        "standby_review_panel": ["canon-sr1"],
        "standby_review_model_configs": ["legacy-sr1"],
        "arbiter": "canon-arb",
        "review_arbiter_model_config": "legacy-arb",
    })
    assert overridden == {
        "fast_extract": "canon-fast",
        "author_reasoning": "canon-author",
        "review_panel": ["canon-r1"],
        "standby_review_panel": ["canon-sr1"],
        "arbiter": "canon-arb",
    }


def test_resource_inventory_import_model_accepts_canonical_four_tiers(tmp_path, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.db import Database
    from edara.framework.ui.resource_api import register_resource_routes
    from edara.framework.ui.server import Workspace

    monkeypatch.setenv("EDARA_PROFILE_TEST_CREDENTIAL", "fixture")
    ws_dir = tmp_path / "topic"
    ws_dir.mkdir()
    db = Database(ws_dir / "research.db")
    try:
        fast_p = {**_payload("fast-tier"), "model": "fast-model"}
        auth_p = {**_payload("auth-tier"), "model": "auth-model"}
        rev_p = {**_payload("rev-tier"), "model": "rev-model"}
        arb_p = {**_payload("arb-tier"), "model": "arb-model"}
        with execution_scope(
            db,
            kind="policy",
            config={
                "mode": "fake",
                "fast_extract": fast_p,
                "author_reasoning": auth_p,
                "review_panel": [rev_p],
                "arbiter": arb_p,
            },
            budget_microusd=10,
        ) as exec_rec:
            exec_id = exec_rec["execution_id"]
    finally:
        db.close()

    store = ProfileStore(tmp_path / "profiles")
    app = FastAPI()
    app.state.profile_store = store
    register_resource_routes(app, lambda run_id: Workspace(ws_dir), store)
    client = TestClient(app)

    for idx, (role, slot_idx, expected_model) in enumerate(
        (
            ("fast_extract", None, "fast-model"),
            ("author_reasoning", None, "auth-model"),
            ("review_panel", 0, "rev-model"),
            ("arbiter", None, "arb-model"),
        )
    ):
        resp = client.post(
            "/api/runs/topic/resource-inventory/import-model",
            json={
                "execution_id": exec_id,
                "role": role,
                **({"index": slot_idx} if slot_idx is not None else {}),
                "expected_version": None,
                "idempotency_key": f"import-4tier-{idx}",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["profile"]["payload"]["model"] == expected_model

    bad = client.post(
        "/api/runs/topic/resource-inventory/import-model",
        json={"execution_id": exec_id, "role": "fast_extract", "index": 0, "expected_version": None, "idempotency_key": "bad-idx"},
    )
    assert bad.status_code == 422
