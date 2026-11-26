"""Critical R5 browser paths over a real local API and fixed, journaled experiment clients."""
from __future__ import annotations

import json
import socket
import threading
import time
from urllib.parse import urlencode, urlsplit

import httpx
import pytest

pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")
import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import expect

from edara.framework.ui.profiles import ProfileStore
from edara.framework.ui.server import create_app, Workspace
from tests.framework.experiment_fixture import setup, clients, Backend
from offline_guard import allow_fixture_endpoint
from tests.framework.test_experiment_api import _wait
from tests.framework.test_research_versions import research
from tests.framework.test_workbench_browser import browser


@pytest.fixture
def experiment_browser(research, tmp_path, monkeypatch, browser):
    db, scientific, contract = research
    experiments, plan, proposal, mandate = setup(research)
    backend = Backend()
    def factory(workspace, worker_db, config):
        author, reference, verifier = clients(worker_db, plan["version_id"])
        return {"implementation": author, "reference_analyst": reference, "implementation_verifier": verifier}
    async def no_live(*args, **kwargs):
        raise AssertionError("Browser acceptance must not send a live model call")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", no_live)
    (db.path.parent / ".writable").write_text("", encoding="utf-8")
    root = tmp_path / "configuration"
    profile = ProfileStore(root).save_execution("离线实验固定配置", {"mode": "fake", "roles": {}},
        expected_version=None, idempotency_key="experiment-fixture-profile")
    app = create_app([db.path.parent], data_root=root, experiment_clients_factory=factory, experiment_backend=backend)
    run = Workspace(db.path.parent).run_id
    def command(action, key, **extra):
        return {"action": action, "plan_version_id": plan["version_id"], "expected_plan_head": plan["version_id"],
            "expected_topic_contract_version": contract["version_id"], "mandate_version": mandate["mandate_version"],
            "mode": "fake", "budget_microusd": 100_000, "idempotency_key": key,
            "execution_profile_version": profile["version_id"], "reason": "Prepare the bounded browser fixture", **extra}
    with TestClient(app) as client:
        created = client.post(f"/api/runs/{run}/experiment-commands", json=command("implement_experiment", "prepare-implementation"))
        assert created.status_code == 202, created.text
        implementation = _wait(client, run, created.json()["execution_id"])["result"]
        checked = client.post(f"/api/runs/{run}/experiment-commands", json=command("verify_implementation", "prepare-verification", implementation_id=implementation["id"]))
        assert checked.status_code == 202, checked.text
        assert _wait(client, run, checked.json()["execution_id"])["result"]["status"] == "ready"
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 8
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    context = browser.new_context(viewport={"width": 1440, "height": 950}, locale="zh-CN", reduced_motion="reduce")
    errors = []
    def local_only(route):
        address = urlsplit(route.request.url)
        if address.scheme in {"http", "https"} and (address.hostname != "127.0.0.1" or address.port != port):
            errors.append("external browser request")
            route.abort()
        else:
            route.continue_()
    context.route("**/*", local_only)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    env = {"page": page, "db": db, "scientific": scientific, "experiments": experiments,
           "backend": backend, "plan": plan, "run": run, "profile": profile, "url": f"http://127.0.0.1:{port}"}
    try:
        yield env
    finally:
        context.close()
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()
        assert errors == []


def _url(env, page, version=None, *, tab=None):
    params = {"run": env["run"]}
    if tab:
        params["tab"] = tab
    if version:
        params["version"] = version
    return env["url"] + "/#/" + page + "?" + urlencode(params)


def test_plan_editor_preserves_typed_local_draft_and_preview_does_not_execute(experiment_browser):
    env, page = experiment_browser, experiment_browser["page"]
    operations = env["db"].fetchone("SELECT COUNT(*) n FROM execution_operations")["n"]
    events = env["db"].fetchone("SELECT COUNT(*) n FROM events")["n"]
    versions = env["db"].fetchone("SELECT COUNT(*) n FROM research_versions")["n"]
    page.goto(_url(env, "process", env["plan"]["version_id"], tab="design"))
    objective = page.get_by_test_id("edit-objective")
    expect(objective).to_be_visible()
    objective.fill("A revised prospective objective that requires fresh independent review")
    page.get_by_test_id("revision-reason").fill("Clarify the prospective design without executing it")
    expect(page.get_by_test_id("draft-status")).to_contain_text("草稿已保存")
    page.reload()
    expect(page.get_by_test_id("edit-objective")).to_have_value("A revised prospective objective that requires fresh independent review")
    page.get_by_test_id("preview-version").click()
    expect(page.get_by_test_id("publish-version")).to_be_visible()
    assert env["db"].fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == versions
    assert env["db"].fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == operations
    assert env["db"].fetchone("SELECT COUNT(*) n FROM events")["n"] == events
    assert not any(request["task_kind"] == "experiment" for request in env["backend"].requests)


def test_browser_execute_requires_preview_and_reanalysis_does_not_claim_scientific_acceptance(experiment_browser):
    env, page = experiment_browser, experiment_browser["page"]
    page.goto(_url(env, "process", tab="runtime"))
    page.get_by_test_id("experiment-action-execute_experiment").click()
    page.get_by_test_id("experiment-profile").select_option(env["profile"]["version_id"])
    page.get_by_test_id("experiment-command-reason").fill("Execute this exact reviewed plan in the isolated fixture")
    page.get_by_test_id("submit-experiment-command").click()
    expect(page.get_by_test_id("execute-preview-confirm")).to_be_enabled()
    assert not any(request["task_kind"] == "experiment" for request in env["backend"].requests)
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/experiment-commands")) as submitted:
        page.get_by_test_id("execute-preview-confirm").click()
    assert submitted.value.ok
    with allow_fixture_endpoint("127.0.0.1", urlsplit(env["url"]).port), httpx.Client(base_url=env["url"], trust_env=False) as client:
        completed = _wait(client, env["run"], submitted.value.json()["execution_id"])
    assert completed["status"] == "completed", completed
    page.get_by_test_id("close-drawer").click()
    page.get_by_label("刷新当前状态").click()
    expect(page.get_by_test_id("experiment-result-card")).to_be_visible()
    expect(page.get_by_test_id("experiment-result-card")).to_contain_text("尚未独立评估")
    page.get_by_test_id("experiment-action-analyze_result").click()
    page.get_by_test_id("experiment-profile").select_option(env["profile"]["version_id"])
    page.get_by_test_id("experiment-command-reason").fill("Analyze and independently recompute only the saved raw result")
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/experiment-commands")) as submitted:
        page.get_by_test_id("submit-experiment-command").click()
    assert submitted.value.ok
    with allow_fixture_endpoint("127.0.0.1", urlsplit(env["url"]).port), httpx.Client(base_url=env["url"], trust_env=False) as client:
        completed = _wait(client, env["run"], submitted.value.json()["execution_id"])
    assert completed["status"] == "completed", completed
    page.get_by_test_id("close-drawer").click()
    page.get_by_label("刷新当前状态").click()
    expect(page.get_by_test_id("experiment-result-card")).to_contain_text("已独立复算")
    expect(page.get_by_test_id("experiment-result-card")).to_contain_text("尚未独立评估")
    assert sum(request["task_kind"] == "experiment" for request in env["backend"].requests) == 1
    page.get_by_test_id("open-experiment-result").click()
    expect(page.get_by_test_id("detail-drawer")).to_contain_text("不执行新的实验")
    assert env["db"].fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='result_assessment'")["n"] == 0
