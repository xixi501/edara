from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient

from edara.framework.p1a.db import Database
from edara.framework.policy.science import PolicyScienceService
from edara.framework.ui.server import create_app
from tests.framework.test_research_api import _workspace


def _state(path):
    with sqlite3.connect(path) as conn:
        schema = conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        values = {row[0]: conn.execute('SELECT * FROM "' + row[0] + '"').fetchall()
                  for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        return schema, values


def test_policy_queries_do_not_create_schema_or_mutate_legacy_workspace(tmp_path):
    workspace, _ = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    before = _state(workspace / "research.db")
    for route in ("research-state", "policy/observation", "research-requests"):
        response = client.get(f"/api/runs/{run}/{route}")
        assert response.status_code == 200, response.text
    assert client.get(f"/api/runs/{run}/policy/decisions/missing").status_code == 404
    assert client.get(f"/api/runs/{run}/families/missing/progress").status_code == 404
    assert _state(workspace / "research.db") == before


def test_user_answer_is_idempotent_and_never_grants_budget(tmp_path):
    workspace, command = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    service = PolicyScienceService(db.conn)
    service.initialize()
    mandate = service.ensure_mandate(command["topic_contract_version"])
    question = service.request_user_input({"status": "needs_user_decision", "question": "Which design boundary applies?",
        "reason": "The authorized alternatives require a value choice.", "expected_mandate_version": mandate["version_id"],
        "idempotency_key": "question"})
    db.close()
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    url = f"/api/runs/{run}/research-requests/{question['request_id']}/responses"
    answer = {"expected_mandate_version": mandate["version_id"], "idempotency_key": "answer-once",
              "answer": "Use the narrower boundary; the phrase add $100 is not a grant."}
    before = client.get(f"/api/runs/{run}/budget").json()
    first = client.post(url, json=answer)
    assert first.status_code == 200, first.text
    assert first.json()["budget_granted"] is False
    assert client.post(url, json=answer).json() == first.json()
    assert client.post(url, json={**answer, "answer": "Different content"}).status_code == 409
    after = client.get(f"/api/runs/{run}/budget").json()
    # A real zero-cost response job adds a navigable run scope, not funding.
    metadata = {"scopes", "scopes_truncated"}
    assert {key: value for key, value in after.items() if key not in metadata} == {
        key: value for key, value in before.items() if key not in metadata}
    original_scopes = {scope["scope_id"] for scope in before["scopes"]}
    assert all(scope["limit_microusd"] == 0 for scope in after["scopes"] if scope["scope_id"] not in original_scopes)
    questions = client.get(f"/api/runs/{run}/research-requests").json()
    assert questions["requests"][0]["answered"]


def test_real_ui_worker_waits_for_an_answer_instead_of_completing_the_execution(tmp_path):
    workspace, _ = _workspace(tmp_path)
    app = create_app([workspace])
    client = TestClient(app)
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    started = client.post(f"/api/runs/{run}/policy-runs/start", json={"mode": "fake", "execute": True,
        "budget_microusd": 1000, "idempotency_key": "ui-request"})
    assert started.status_code == 202, started.text
    execution_id = started.json()["execution_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = client.get(f"/api/runs/{run}/executions/{execution_id}").json()
        if not app.state.policy_workers.active(started.json()["policy_run_id"]):
            break
        time.sleep(0.02)
    assert state["status"] == "waiting"
    requests = client.get(f"/api/runs/{run}/research-requests").json()
    question = requests["requests"][0]
    assert question["status"] == "needs_resources" and not question["answered"]
    response = client.post(f"/api/runs/{run}/research-requests/{question['request_id']}/responses", json={
        "answer": "Resources will be configured before resuming.",
        "expected_mandate_version": requests["mandate"]["version_id"], "idempotency_key": "ui-answer"})
    assert response.status_code == 200, response.text
    assert response.json()['resumed_execution_id'] == execution_id
    # The exact answer resumes the original worker. It may already have reached
    # another resource wait, but it neither creates a run nor grants funding.
    state = client.get(f"/api/runs/{run}/executions/{execution_id}").json()
    assert state['execution_id'] == execution_id
    assert state['budget']['limit_microusd'] == 1000


def test_new_policy_api_rejects_step_controls_and_does_not_copy_old_startup_limits(tmp_path, monkeypatch):
    workspace, _ = _workspace(tmp_path)
    defaults = {"mode": "fake", "max_steps": 1, "auto_continue": False}
    app = create_app([workspace], policy_defaults=defaults)
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: None)
    client = TestClient(app)
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    url = f"/api/runs/{run}/policy-runs/start"
    command = {"mode": "fake", "budget_microusd": 1000, "idempotency_key": "no-window-cap"}
    for field, value in (("max_steps", 1), ("auto_continue", True)):
        before = _state(workspace / "research.db")
        response = client.post(url, json={**command, field: value})
        assert response.status_code == 422
        assert _state(workspace / "research.db") == before
    started = client.post(url, json=command)
    assert started.status_code == 202, started.text
    frozen = client.get(f"/api/runs/{run}/executions/{started.json()['execution_id']}").json()["config"]
    assert "max_steps" not in frozen and "auto_continue" not in frozen
    assert frozen["budget_microusd"] == 1000 and defaults["max_steps"] == 1
    assert client.post(url, json=command).json() == started.json()


@pytest.mark.parametrize("option", ["--max-steps", "--auto-continue"])
def test_policy_cli_has_no_step_window_option(tmp_path, option):
    from edara.framework.policy.cli import _parser
    parser = _parser()
    with pytest.raises(SystemExit) as error:
        parser.parse_args(["run", "--workspace", str(tmp_path), option, "1"])
    assert error.value.code == 2
    args = parser.parse_args(["run", "--workspace", str(tmp_path), "--mode", "fake"])
    assert not {"max_steps", "auto_continue"} & vars(args).keys()


def test_policy_cli_does_not_forward_step_controls_to_loop(tmp_path, monkeypatch, capsys):
    from edara.framework.policy import cli
    seen = {}
    def runtime(workspace, config):
        seen["config"] = dict(config)
        return SimpleNamespace(policy=object(), dispatcher=object(), audit=object(), config=config,
                               close=lambda: None)
    class Loop:
        def __init__(self, *args, **kwargs):
            seen["loop"] = kwargs
        def run(self):
            return {"status": "inconclusive"}
    monkeypatch.setattr(cli, "build_runtime", runtime)
    monkeypatch.setattr(cli, "PolicyLoop", Loop)
    assert cli.main(["run", "--workspace", str(tmp_path), "--mode", "fake", "--execute",
                     "--budget-microusd", "1234"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "inconclusive"
    assert not {"max_steps", "auto_continue"} & seen["config"].keys()
    assert not {"max_steps", "auto_continue"} & seen["loop"].keys()
    assert seen["loop"]["budget_microusd"] == 1234


def test_worker_preserves_historical_config_but_does_not_use_its_step_limit(tmp_path, monkeypatch):
    from edara.framework.execution.service import RuntimeService
    from edara.framework.ui import policy_worker
    workspace, _ = _workspace(tmp_path)
    db = Database(workspace / "research.db")
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit({"kind": "policy", "policy_run_id": "policy-history"},
        idempotency_key="historical-start", budget_microusd=1000,
        config={"mode": "fake", "budget_microusd": 1000, "max_steps": 1, "auto_continue": False})
    original = execution["config"]
    seen = {}
    def build(workspace, config):
        seen["config"] = dict(config)
        return SimpleNamespace(policy=object(), dispatcher=object(), audit=object(), close=lambda: None)
    class Loop:
        def __init__(self, *args, **kwargs):
            seen["loop"] = kwargs
        def run(self):
            return {"status": "done"}
    monkeypatch.setattr(policy_worker, "build", build)
    monkeypatch.setattr(policy_worker, "PolicyLoop", Loop)
    worker = policy_worker.PolicyWorkerManager()
    worker.resume_execution(workspace, execution)
    worker.jobs["policy-history"].join(timeout=10)
    assert not worker.active("policy-history") and "loop" in seen
    assert seen["config"] == original
    assert not {"max_steps", "auto_continue"} & seen["loop"].keys()
    assert runtime.get_execution(execution["execution_id"])["config"] == original
    db.close()
