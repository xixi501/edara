import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.bindings import ResourceBindingService
from edara.framework.ui.profiles import ProfileStore, validate_model
from edara.framework.ui.resource_api import register_resource_routes
from tests.framework.test_experiment_effects import db
from tests.framework.test_experiment_effects import job
from tests.framework.test_resource_bindings import NEED, POLICY, model, waiting
from tests.framework.test_generic_capacity import generic_profile


def app_client(db, store, wakes):
    import sqlite3
    workspace = SimpleNamespace(db_path=db.path, path=db.path.parent,
        connect=lambda: sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True))
    app = FastAPI()
    register_resource_routes(app, lambda identity: workspace, store,
                             lambda app, workspace, execution: wakes.append(execution["execution_id"]))
    return TestClient(app)


def selection(store, names, identity):
    ids = []
    for name in names:
        _, payload = model(name)
        ids.append(store.save_model(name, payload, expected_version=None, idempotency_key="model:" + name)["version_id"])
    return store.save_execution(identity, {"mode": "fake", "experiment_model_profiles": ids},
                                expected_version=None, idempotency_key="execution:" + identity)["version_id"]


def test_supply_api_partial_then_ready_and_plain_catalog_save_does_not_wake(db, tmp_path, monkeypatch):
    from edara.framework.experiments.responsibility import read_research_response, requests as resp_requests
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-value")
    execution, _ = waiting(db)
    req_id = resp_requests(db.conn)[-1]["request_id"]
    store, wakes = ProfileStore(tmp_path), []
    one = selection(store, ["a"], "partial")
    client = app_client(db, store, wakes)
    assert wakes == []
    before = RuntimeService(db.conn).budget("topic")
    request = {"execution_id": execution, "execution_profile_version": one, "expected_revision": 0,
        "expected_control_revision": 0, "expected_mandate_version": None, "idempotency_key": "supply-one", "reason": "Supply the missing resource"}
    response = client.post(f"/api/runs/topic/research-requests/{req_id}/resources", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "needs_resources" and not response.json()["resumed"]
    assert read_research_response(db.conn, req_id) is None and wakes == []
    two = selection(store, ["a", "b"], "complete")
    request.update(execution_profile_version=two, expected_revision=1, idempotency_key="supply-both")
    response = client.post(f"/api/runs/topic/research-requests/{req_id}/resources", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["resumed"] and wakes == [execution]
    answer = read_research_response(db.conn, req_id)
    assert answer["answer"]["resolution"] == "resources_provided"
    assert answer["budget_granted"] is False
    assert RuntimeService(db.conn).budget("topic") == before
    value = client.get("/api/runs/topic/resource-inventory", params={"execution_id": execution}).json()
    assert value["resource_binding_revision"] == 2
    assert value["execution"]["control_revision"] == 1
    assert "fixture-value" not in json.dumps(value)


def test_resource_apply_replay_does_not_resume_after_human_pause(db, tmp_path, monkeypatch):
    from edara.framework.experiments.responsibility import requests as resp_requests
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    execution, _ = waiting(db)
    req_id = resp_requests(db.conn)[-1]["request_id"]
    store, wakes = ProfileStore(tmp_path), []
    selected = selection(store, ["a", "b"], "complete")
    client = app_client(db, store, wakes)
    request = {"execution_id": execution, "execution_profile_version": selected, "expected_revision": 0,
        "expected_control_revision": 0, "idempotency_key": "supply", "reason": "Supply requested models"}
    first = client.post(f"/api/runs/topic/research-requests/{req_id}/resources", json=request)
    assert first.status_code == 200, first.text
    runtime = RuntimeService(db.conn)
    runtime.control(execution, "pause", expected_control_revision=1, idempotency_key="human-pause")
    again = client.post(f"/api/runs/topic/research-requests/{req_id}/resources", json=request)
    assert again.status_code == 200, again.text
    assert not again.json()["resumed"] and wakes == [execution]
    assert runtime.get_execution(execution)["desired_control"] == "pause"


def test_imported_frozen_role_is_catalog_only_and_does_not_authorize_subject(db, tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    _, payload = model("existing-role")
    with execution_scope(db, kind="policy", config={"mode": "fake", "policy_model_config": payload}, budget_microusd=10) as previous:
        pass
    client = app_client(db, ProfileStore(tmp_path), [])
    answer = client.post("/api/runs/topic/resource-inventory/import-model", json={"execution_id": previous["execution_id"],
        "role": "policy_model_config", "expected_version": None, "idempotency_key": "import"})
    assert answer.status_code == 200, answer.text
    assert not answer.json()["authorized_for_experiment"] and not answer.json()["resumed"]
    entries = client.get("/api/runs/topic/resource-inventory").json()["entries"]
    assert len(entries) == 1 and entries[0]["authorized"] is False


def test_preparation_profile_preserves_policy_and_maximum_profile_validation_is_pure(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    profile = generic_profile().model_dump(mode="json")
    valid = validate_model(profile)
    assert valid["ready"] and not valid["network_checked"]
    bad = {**profile, "capability_verified": False}
    assert not validate_model(bad)["ready"]
    store = ProfileStore(tmp_path)
    saved = store.save_execution("prepare", {"mode": "fake", "authorization_scope": "preparation", "preparation": POLICY},
        expected_version=None, idempotency_key="prep")
    frozen = store.resolve_execution(saved["version_id"], purpose="preparation")
    assert frozen["preparation"]["schema_version"] == "experiment-preparation/v1"
    assert frozen["authorization_scope"] == "preparation"
    assert store.resolve_resources(saved["version_id"]) == {
        "resource_grants": [], "experiment_model_profiles": {}, "preparation_resources": [], "preparation_sources": []}


def test_global_resource_registration_needs_no_topic_or_preknown_source_hash(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    store = ProfileStore(tmp_path)
    source = {"source_id": "public-corpus", "kind": "public_http", "locator": "https://example.org/data.json",
              "purpose": "Candidate material for later preparation", "sha256": None}
    record = store.save_execution("materials", {"mode": "fake", "preparation_sources": [source]},
                                  expected_version=None, idempotency_key="source")
    app = FastAPI()
    def no_topic(identity):
        raise AssertionError("Global resource catalog must not open a topic")
    register_resource_routes(app, no_topic, store)
    with TestClient(app) as client:
        response = client.get("/api/resource-inventory")
        assert response.status_code == 200
        item = response.json()["entries"][0]
        assert item["status"] == "registered_source" and not item["available"] and not item["authorized"]
        assert item["source"]["sha256"] is None and item["configuration_versions"] == [record["version_id"]]
    assert not list(tmp_path.rglob("research.db"))


def test_gpu_supply_starts_validation_without_pretending_request_is_satisfied(db, tmp_path):
    from edara.framework.execution.context import job_scope
    from edara.framework.execution.store import digest
    from edara.framework.experiments.bindings import effective_config
    from edara.framework.experiments.catalog import inventory, match_requirements
    from edara.framework.experiments.effects import EffectService
    from edara.framework.experiments.responsibility import read_research_response, requests as resp_requests
    needs = [{"need_id": "gpu", "kind": "compute", "reason": "A measured GPU capability is needed",
              "minimum": {"gpu_count": 1}, "require_verified": True}]
    execution, _ = waiting(db, needs=needs)
    req_id = resp_requests(db.conn)[-1]["request_id"]
    store, wakes = ProfileStore(tmp_path), []
    selected = store.save_execution("gpu", {"mode": "fake", "experiment": {
        "endpoint": "unix:///var/run/docker.sock", "environment_id": "unprepared", "gpu_devices": ["0"],
        "cost_per_hour_microusd": 0}}, expected_version=None, idempotency_key="gpu-profile")["version_id"]
    client = app_client(db, store, wakes)
    request = {"execution_id": execution, "execution_profile_version": selected, "expected_revision": 0,
        "expected_control_revision": 0, "idempotency_key": "gpu-supply", "reason": "Supply GPU for validation"}
    answer = client.post(f"/api/runs/topic/research-requests/{req_id}/resources", json=request)
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "needs_validation" and answer.json()["resumed"]
    assert answer.json()["can_continue"] is False and wakes == [execution]
    assert read_research_response(db.conn, req_id) is None
    with execution_scope(db, kind="policy", execution_id=execution):
        task = job(db, "probe-child")
        with job_scope(db, task):
            ResourceBindingService(db.conn).pin(task)
            config = effective_config(db.conn, job_id=task)
            effects = EffectService(db.conn)
            effects.initialize()
            effects.prepare("probe", job_id=task, kind="environment_probe",
                            request={"backend_config_sha256": digest(config["experiment"])})
            effects.claim("probe", job_id=task)
            effects.capture("probe", {"status": "succeeded", "capabilities": {"gpu_count": 1}}, cost_microusd=0)
            assert match_requirements(needs, inventory(db.conn, config=config))["satisfied"]
