"""R5 HTTP tests use the real experiment/R1/R2 services with fixed model/backend outputs."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from edara.framework.experiments.responsibility import read_mandate
from edara.framework.p1a.db import Database
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.service import ResearchService
from edara.framework.ui.profiles import ProfileStore
from edara.framework.ui.server import Workspace, create_app
from tests.framework.experiment_fixture import setup, clients, Backend
from tests.framework.test_research_versions import research


def _state(path):
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return (conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall(),
                {name: conn.execute('SELECT * FROM "' + name + '"').fetchall() for name in tables})


def _wait(client, run, execution_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run}/executions/{execution_id}")
        assert response.status_code == 200, response.text
        value = response.json()
        if value["status"] not in {"queued", "running", "draining"}:
            return value
        time.sleep(0.01)
    raise AssertionError("The isolated background experiment did not finish: " + str(value))


@pytest.fixture
def experiment_api(research, tmp_path, monkeypatch):
    db, scientific, contract = research
    experiments, plan, proposal, mandate = setup(research)
    backend = Backend()
    def factory(workspace, worker_db, config):
        author, reference, verifier = clients(worker_db, plan["version_id"])
        return {"implementation": author, "reference_analyst": reference, "implementation_verifier": verifier}
    async def no_live(*args, **kwargs):
        raise AssertionError("An experiment API fixture must not call a live model")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", no_live)
    app = create_app([db.path.parent], data_root=tmp_path / "profiles",
                     experiment_clients_factory=factory, experiment_backend=backend)
    run = Workspace(db.path.parent).run_id
    with TestClient(app) as client:
        yield {"client": client, "run": run, "db": db, "scientific": scientific, "contract": contract,
               "experiments": experiments, "plan": plan, "mandate": mandate, "backend": backend,
               "app": app, "root": tmp_path / "profiles"}
    for worker in list(app.state.experiment_workers.threads.values()):
        worker.join(timeout=3)
        assert not worker.is_alive()


def _command(env, action, key, **extra):
    plan = env["plan"]
    return {"action": action, "plan_version_id": plan["version_id"], "expected_plan_head": plan["version_id"],
            "expected_topic_contract_version": plan["topic_contract_version"],
            "mandate_version": env["mandate"]["mandate_version"], "mode": "fake", "budget_microusd": 100_000,
            "idempotency_key": key, "reason": "Run the explicitly bounded offline experiment action", "parameters": {}, **extra}


def _submit(env, action, key, **extra):
    body = _command(env, action, key, **extra)
    response = env["client"].post(f"/api/runs/{env['run']}/experiment-commands", json=body)
    assert response.status_code == 202, response.text
    value = _wait(env["client"], env["run"], response.json()["execution_id"])
    assert value["status"] == "completed", value
    return value["result"], response.json(), body


def _ready(env):
    implementation, _, _ = _submit(env, "implement_experiment", "implementation")
    verified, _, _ = _submit(env, "verify_implementation", "verify", implementation_id=implementation["id"])
    assert verified["status"] == "ready"
    return implementation


def test_experiment_get_and_preview_are_pure_reads_and_do_not_infer_success(experiment_api):
    env = experiment_api
    before = _state(env["db"].path)
    snapshot = env["client"].get(f"/api/runs/{env['run']}/experiment-state")
    assert snapshot.status_code == 200
    assert snapshot.json()["plans"][0]["version_id"] == env["plan"]["version_id"]
    assert snapshot.json()["results"] == []
    request = {key: _command(env, "execute_experiment", "unused")[key]
               for key in ("plan_version_id", "expected_plan_head", "expected_topic_contract_version", "mandate_version")}
    preview = env["client"].post(f"/api/runs/{env['run']}/experiment-previews", json=request)
    assert preview.status_code == 200, preview.text
    assert not preview.json()["can_execute"]
    assert env["client"].get(f"/api/runs/{env['run']}/experiment-results/missing").status_code == 404
    assert _state(env["db"].path) == before
    assert env["backend"].requests == []


def test_http_execute_and_reanalysis_use_exact_saved_result_and_keep_scientific_acceptance_separate(experiment_api):
    env = experiment_api
    implementation = _ready(env)
    payload = _command(env, "execute_experiment", "execute", implementation_id=implementation["id"])
    preview = env["client"].post(f"/api/runs/{env['run']}/experiment-previews", json={k: payload[k] for k in
        ("plan_version_id", "expected_plan_head", "expected_topic_contract_version", "mandate_version", "implementation_id")}).json()
    assert preview["can_execute"]
    result, response, body = _submit(env, "execute_experiment", "execute", implementation_id=implementation["id"],
                                    expected_preview_fingerprint=preview["binding_fingerprint"])
    assert result["execution_status"] == "succeeded" and result["empirical_acceptance"] == "not_reviewed"
    requests_before = len(env["backend"].requests)
    replay = env["client"].post(f"/api/runs/{env['run']}/experiment-commands", json=body)
    assert replay.status_code == 202 and replay.json()["execution_id"] == response["execution_id"]
    assert len(env["backend"].requests) == requests_before
    analysis, _, _ = _submit(env, "analyze_result", "analyze", result_id=result["result_id"])
    assert analysis["verification"]["status"] == "verified"
    assert sum(r["task_kind"] == "experiment" for r in env["backend"].requests) == 1
    detail = env["client"].get(f"/api/runs/{env['run']}/experiment-results/{result['result_id']}").json()
    assert detail["raw"] == result["raw"] and len(detail["analyses"]) == 1
    assert detail["empirical_acceptance"] == "not_reviewed"
    assert env["db"].fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind IN ('result_assessment','study_synthesis')")["n"] == 0


def test_reference_disagreement_is_not_exposed_as_a_valid_scientific_result(experiment_api):
    env = experiment_api
    implementation = _ready(env)
    result, _, _ = _submit(env, "execute_experiment", "run-mismatch", implementation_id=implementation["id"])
    env["backend"].mismatch = True
    analysis, _, _ = _submit(env, "analyze_result", "analyze-mismatch", result_id=result["result_id"])
    assert analysis["verification"]["status"] == "mismatch"
    assert env["experiments"].get_result(result["result_id"])["empirical_acceptance"] == "not_reviewed"


def test_async_command_returns_before_backend_finishes_and_stop_preserves_late_facts(experiment_api):
    env = experiment_api
    implementation = _ready(env)
    entered, release = threading.Event(), threading.Event()
    original = env["backend"].run
    def delayed(job, request, **kwargs):
        if request["task_kind"] == "experiment":
            entered.set()
            assert release.wait(5)
        return original(job, request, **kwargs)
    env["backend"].run = delayed
    try:
        response = env["client"].post(f"/api/runs/{env['run']}/experiments", json={k: v for k, v in
            _command(env, "execute_experiment", "delayed", implementation_id=implementation["id"]).items() if k != "action"})
        assert response.status_code == 202
        assert entered.wait(3), "The background worker did not reach its explicit backend"
        execution_id = response.json()["execution_id"]
        running = env["client"].get(f"/api/runs/{env['run']}/executions/{execution_id}").json()
        assert running["status"] == "running"
        control = env["client"].post(f"/api/runs/{env['run']}/executions/{execution_id}/controls", json={
            "action": "stop", "expected_control_revision": running["control_revision"], "idempotency_key": "stop-delayed",
            "reason": "Stop the original execution without resending it", "actor": "user"})
        assert control.status_code == 202
    finally:
        release.set()
    stopped = _wait(env["client"], env["run"], execution_id)
    assert stopped["status"] == "stopped"
    deadline = time.monotonic() + 3
    while not env["experiments"].snapshot()["results"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert env["experiments"].snapshot()["results"][0]["empirical_acceptance"] == "not_reviewed"


def test_unknown_http_replay_returns_original_execution_without_another_backend_send(experiment_api):
    env = experiment_api
    implementation = _ready(env)
    env["backend"].status = "unknown"
    body = _command(env, "execute_experiment", "uncertain", implementation_id=implementation["id"])
    response = env["client"].post(f"/api/runs/{env['run']}/experiment-commands", json=body)
    waiting = _wait(env["client"], env["run"], response.json()["execution_id"])
    assert waiting["status"] == "waiting"
    count = len(env["backend"].requests)
    replay = env["client"].post(f"/api/runs/{env['run']}/experiment-commands", json=body)
    assert replay.status_code == 202 and replay.json()["execution_id"] == waiting["execution_id"]
    assert len(env["backend"].requests) == count


def test_command_cannot_forge_internal_identity_or_resource_authority(experiment_api):
    env = experiment_api
    count = env["db"].fetchone("SELECT COUNT(*) n FROM execution_state")["n"]
    body = _command(env, "execute_experiment", "forged")
    for extra in ({"job_id": "forged"}, {"execution_context": {"source": "policy"}},
                  {"parameters": {"resource_grants": [{"kind": "local", "path": "not-authorized"}]}}):
        response = env["client"].post(f"/api/runs/{env['run']}/experiment-commands", json={**body, **extra})
        assert response.status_code == 422, response.text
    assert env["db"].fetchone("SELECT COUNT(*) n FROM execution_state")["n"] == count


def test_registered_resource_preparation_uses_frozen_grant_and_public_view_hides_host_path(experiment_api, tmp_path):
    env = experiment_api
    path = tmp_path / "bounded-input.json"
    path.write_text('{"unit_ids":["u1","u2"]}', encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    store = ProfileStore(env["root"])
    profile = store.save_execution("resource-fixture", {"mode": "fake", "roles": {}, "resource_grants": [{
        "kind": "local", "path": str(path.resolve()), "sha256": sha, "visibility": ["executor"], "max_bytes": 1024}]},
        expected_version=None, idempotency_key="resource-profile")
    resources, _, _ = _submit(env, "prepare_resources", "resource-import", execution_profile_version=profile["version_id"],
        parameters={"resources": [{"path": str(path.resolve()), "expected_sha256": sha, "visibility": ["executor"], "max_bytes": 1024}]})
    snapshot = env["client"].get(f"/api/runs/{env['run']}/experiment-state")
    assert snapshot.status_code == 200 and snapshot.json()["resources"][0]["sha256"] == sha
    assert str(path.resolve()) not in snapshot.text and "local_path" not in snapshot.text


def test_explicit_experiment_authorization_changes_mandate_without_granting_money(research, tmp_path):
    db, scientific, contract = research
    mandate = _ensure_mandate(db.conn, contract["version_id"])
    app = create_app([db.path.parent], data_root=tmp_path / "config")
    run = Workspace(db.path.parent).run_id
    with TestClient(app) as client:
        body = {"expected_mandate_version": mandate["mandate_version"], "mode": "fake", "budget_microusd": 0,
                "reason": "Explicitly authorize the bounded experimental research stage", "idempotency_key": "enable-experiment"}
        response = client.post(f"/api/runs/{run}/experiment-authorizations", json=body)
        assert response.status_code == 202, response.text
        execution = _wait(client, run, response.json()["execution_id"])
        assert execution["status"] == "completed", execution
        assert execution["result"]["budget_granted"] is False
        assert "experiment_plan" in read_mandate(db.conn)["allowed_artifact_kinds"]
        budget = client.get(f"/api/runs/{run}/budget").json()
        assert budget["settled_cost_microusd"] == budget["outstanding_hold_microusd"] == 0
        assert not budget["initialized"]
