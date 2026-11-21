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
