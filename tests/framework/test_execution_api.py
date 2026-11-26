from __future__ import annotations

import hashlib
import sqlite3
import threading
import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.ui.server import create_app
from tests.framework.test_research_api import _legacy, _schema, _workspace
from tests.framework.test_execution_operations import _prepare, _raw


def test_execution_gets_do_not_initialize_or_write_legacy_schema(tmp_path):
    workspace = _legacy(tmp_path)
    path = workspace / "research.db"
    before, schema = hashlib.sha256(path.read_bytes()).hexdigest(), _schema(path)
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    for suffix in ("execution-state", "executions", "budget", "operations"):
        response = client.get(f"/api/runs/{run}/{suffix}")
        assert response.status_code == 200, response.text
    assert client.get(f"/api/runs/{run}/budget").json()["initialized"] is False
    assert _schema(path) == schema
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def _http_raw(prepared, status=500, *, headers=None, code='internal_error'):
    import base64
    import json
    from edara.framework.domain.live import RawModelResponse
    return RawModelResponse(
        status_code=status,
        headers=headers or {},
        request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(
            json.dumps({'error': {'code': code, 'message': 'Fixture provider failure'}}).encode()
        ).decode(),
    )


def test_model_recovery_preview_and_apply_keep_paused_without_worker(tmp_path,monkeypatch):
    workspace=_legacy(tmp_path);path=workspace/'research.db'
    db=Database(path)
    with execution_scope(db,kind='fixture',config={'recovery_policy':{}},budget_microusd=100_000) as execution:
        operations,prepared=_prepare(db);operations.claim('op-1');operations.capture_raw('op-1',1,_http_raw(prepared))
        RuntimeService(db.conn).finish(execution['execution_id'],'paused',error='Saved fixture HTTP 500')
    original=operations.get('op-1');budget=RuntimeService(db.conn).budget();db.close()
    async def forbidden(*args,**kwargs):
        pytest.fail('Recovery preview/apply cannot send model requests')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',forbidden)
    client=TestClient(create_app([workspace]));run=client.get('/api/runs').json()['runs'][0]['run_id']
    prefix=f"/api/runs/{run}/executions/{execution['execution_id']}"
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    response=client.get(prefix+'/model-recovery-preview')
    assert response.status_code==200,response.text
    preview=response.json()
    assert preview['protocol']=='execution-model-recovery/v1'
    assert preview['applicable'] is False and preview['real_model_calls']==0
    assert any(item.get('code')=='resilience_inline' for item in preview['blocking_reasons'])
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    request={'idempotency_key':'adopt-model-recovery','actor':'user','reason':'Fixed offline recovery test',
        'expected_preview_id':'resilience-inline','expected_control_revision':0}
    applied=client.post(prefix+'/model-recovery',json=request)
    assert applied.status_code==409
    assert applied.json()['detail']['code']=='recovery_preview_conflict'
    state=client.get(prefix).json()
    assert state['status']=='paused' and state['inflight']==0 and not (state.get('worker') or {}).get('lease_valid')
    assert state['config']==execution['config']
    db=Database(path)
    try:
        assert OperationService(db.conn).get('op-1')==original
        assert RuntimeService(db.conn).budget()==budget
    finally:db.close()


@pytest.mark.parametrize("with_operation", [False, True])
def test_ui_summary_counts_orphan_calls_and_operation_liabilities_once(tmp_path, with_operation):
    workspace = _legacy(tmp_path)
    db = Database(workspace / "research.db")
    db.execute(
        "CREATE TABLE IF NOT EXISTS calls ("
        "call_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, kind TEXT NOT NULL, provider TEXT NOT NULL, "
        "model TEXT NOT NULL, phase TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, "
        "request_sha256 TEXT, response_sha256 TEXT, cost_microusd INTEGER NOT NULL DEFAULT 0, "
        "held_microusd INTEGER NOT NULL DEFAULT 0, request_json TEXT, response_json TEXT, error TEXT, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               ("legacy-job", "fixture", "fixture", "p2", "done", "{}", "now"))
    for identity, job, cost, held, phase in (("legacy-bound", "legacy-job", 17, 0, "settled"),
                                            ("legacy-orphan", "missing-job", 346, 73, "unknown")):
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,held_microusd,"
                   "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (identity, job, "fixture", "live", "historical", phase, cost, held, "now", "now"))
    db.conn.commit()
    operation_hold = 0
    if with_operation:
        with execution_scope(db, kind="fixture", budget_microusd=1_000_000):
            operations, prepared = _prepare(db)
            operations.claim("op-1")
            operations.capture_raw("op-1", 1, _raw(prepared, usage=False))
            operations.process_saved("op-1")
            operation_hold = prepared.quote.cost_bound_microusd
    expected = RuntimeService(db.conn).budget()
    db.close()
    path = workspace / "research.db"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    client = TestClient(create_app([workspace]))
    summary = client.get("/api/runs").json()["runs"][0]
    prefix = f"/api/runs/{summary['run_id']}"
    assert summary["cost_microusd"] == 436 + operation_hold
    assert summary["cost_microusd"] == expected["settled_cost_microusd"] + expected["outstanding_hold_microusd"]
    assert sum(summary["cost_by_phase"].values()) == summary["cost_microusd"]
    assert summary["cost_by_phase"]["legacy_unattributed"] == 419
    assert summary["cost_by_phase"]["p2"] == 17
    assert summary["cost_breakdown"]["unknown_hold_microusd"] == 73 + operation_hold
    assert summary["cost_breakdown"]["outstanding_hold_microusd"] == 73 + operation_hold
    ledger = client.get(prefix + "/ledger").json()
    assert ledger["cost_microusd"] == summary["cost_microusd"]
    assert ledger["cost_breakdown"] == summary["cost_breakdown"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("amount", [True, 1.5, "100"])
def test_budget_api_rejects_coerced_noninteger_amounts(tmp_path, amount):
    client = TestClient(create_app([_legacy(tmp_path)]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    for action in ("open", "grants"):
        response = client.post(f"/api/runs/{run}/budget/{action}", json={
            "amount_microusd": amount, "idempotency_key": "bad", "actor": "user", "reason": "Budget request"})
        assert response.status_code == 422


def test_http_policy_root_is_persisted_before_worker_and_stop_is_terminal(tmp_path, monkeypatch):
    workspace = _legacy(tmp_path)
    app = create_app([workspace])
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: None)
    client = TestClient(app)
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run}"
    command = {"mode": "fake", "budget_microusd": 1000, "idempotency_key": "start"}
    first = client.post(f"{prefix}/policy-runs/start", json=command)
    assert first.status_code == 202, first.text
    assert client.post(f"{prefix}/policy-runs/start", json=command).json() == first.json()
    generic = client.post(f"{prefix}/executions", json={"kind": "policy", "parameters": command})
    assert generic.status_code == 202
    assert generic.json()["execution_id"] == first.json()["execution_id"]
    assert client.post(f"{prefix}/executions", json={"kind": "shell", "parameters": command}).status_code == 422
    execution_id = first.json()["execution_id"]
    execution = client.get(f"{prefix}/executions/{execution_id}").json()
    assert execution["status"] == "queued"
    assert client.get(f"{prefix}/jobs/{execution_id}").json()["kind"] == "execution_root"
    path = f"{prefix}/executions/{execution_id}/controls"
    pause = {"action": "pause", "expected_control_revision": 0, "idempotency_key": "pause", "reason": "Pause this run"}
    assert client.post(path, json=pause).json()["effective_state"] == "paused"
    stale = {**pause, "action": "stop", "idempotency_key": "stale"}
    assert client.post(path, json=stale).status_code == 409
    stop = {**stale, "expected_control_revision": 1, "idempotency_key": "stop"}
    assert client.post(path, json=stop).json()["effective_state"] == "stopped"
    resume = {**stop, "action": "resume", "expected_control_revision": 2, "idempotency_key": "resume"}
    assert client.post(path, json=resume).status_code == 409
    assert client.get(f"{prefix}/executions/{execution_id}").json()["status"] == "stopped"
    assert client.post(path, json={**pause, "source": "system"}).status_code == 422


def test_http_local_scientific_edit_can_save_while_paid_owner_is_active(tmp_path):
    workspace, command = _workspace(tmp_path)
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    ready, release = threading.Event(), threading.Event()

    def owner():
        db = Database(workspace / "research.db")
        try:
            with execution_scope(db, kind="active_research", budget_microusd=0):
                ready.set()
                release.wait(10)
        finally:
            db.close()

    worker = threading.Thread(target=owner)
    worker.start()
    try:
        assert ready.wait(5)
        response = client.post(f"/api/runs/{run}/artifacts/idea/versions", json=command)
        assert response.status_code == 200, response.text
        with sqlite3.connect(workspace / "research.db") as conn:
            has_ops = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'").fetchone()
            assert (conn.execute("SELECT COUNT(*) FROM execution_operations").fetchone()[0] == 0) if has_ops else True
            assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='fake_call'").fetchone()[0] == 0
    finally:
        release.set()
        worker.join(timeout=5)


def test_saved_raw_reconciliation_api_never_accepts_client_supplied_billing(tmp_path):
    workspace = _legacy(tmp_path)
    db = Database(workspace / "research.db")
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        operations, prepared = _prepare(db)
        operations.claim("op-1")
        operations.capture_raw("op-1", 1, _raw(prepared, usage=False))
    original = OperationService(db.conn).get("op-1")
    db.close()
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run}"
    request = {"idempotency_key": "reconcile", "actor": "user", "reason": "Consume saved response",
               "expected_request_hash": original["request_hash"],
               "evidence": {"kind": "saved_raw", "raw_id": original["raw"]["raw_id"]}}
    unsupported = client.post(f"{prefix}/operations/op-1/reconciliations", json={
        **request, "evidence": {"kind": "saved_raw", "raw_id": original["raw"]["raw_id"], "cost_microusd": 0}})
    assert unsupported.status_code == 422
    response = client.post(f"{prefix}/operations/op-1/reconciliations", json=request)
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        execution = client.get(f"{prefix}/executions/{response.json()['execution_id']}").json()
        if execution["status"] not in {"queued", "running", "draining"}:
            break
        time.sleep(0.02)
    assert execution["status"] == "completed", execution
    assert execution["result"]["billing_status"] == "billing_unknown"
    after = client.get(f"{prefix}/operations/op-1").json()
    assert after["job_id"] == original["job_id"]
    assert len(after["attempts"]) == 1
    assert client.get(f"{prefix}/budget").json()["unknown_hold_microusd"] > 0
    assert client.post(f"{prefix}/operations/op-1/reconciliations", json=request).json()["execution_id"] == response.json()["execution_id"]


@pytest.mark.parametrize("command", [{"kind": "p2"}, {"kind": "policy"},
                                      {"kind": "research_review", "bundle_id": "missing-request"}])
def test_http_unsupported_resume_is_rejected_before_control_mutation(tmp_path, command):
    workspace = _legacy(tmp_path)
    db = Database(workspace / "research.db")
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit(command, idempotency_key="stage", budget_microusd=0, config={"mode": "fake"})
    client = TestClient(create_app([workspace]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    path = f"/api/runs/{run}/executions/{execution['execution_id']}"
    view = client.get(path).json()
    assert view["resume_channel"] == "cli"
    assert "resume" not in view["available_actions"]
    response = client.post(path + "/controls", json={"action": "resume", "expected_control_revision": 0,
        "idempotency_key": "resume-stage", "reason": "Resume persistent execution"})
    assert response.status_code == 422
    actual = runtime.get_execution(execution["execution_id"])
    assert actual["control_revision"] == 0
    assert actual["status"] == "queued"
    assert actual["config_sha256"] == execution["config_sha256"]
    assert db.fetchone("SELECT COUNT(*) n FROM execution_control_events")["n"] == 0
    db.close()


def test_http_can_resume_queued_or_orphaned_policy_with_same_config_and_budget(tmp_path, monkeypatch):
    workspace = _legacy(tmp_path)
    app = create_app([workspace])
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: None)
    resumed = []
    monkeypatch.setattr(app.state.policy_workers, "resume_execution", lambda path, state: resumed.append(state))
    client = TestClient(app)
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    prefix = f"/api/runs/{run}"
    started = client.post(prefix + "/policy-runs/start", json={"mode": "fake",
        "budget_microusd": 1000, "idempotency_key": "start"}).json()
    path = f"{prefix}/executions/{started['execution_id']}"
    before = client.get(path).json()
    assert "resume" in before["available_actions"]
    command = {"action": "resume", "expected_control_revision": 0,
               "idempotency_key": "resume-queued", "reason": "Resume queued worker after restart"}
    assert client.post(path + "/controls", json=command).status_code == 202
    db = Database(workspace / "research.db")
    runtime = RuntimeService(db.conn)
    with db.conn:
        db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (started["execution_id"],))
    orphaned = client.get(path).json()
    assert "resume" in orphaned["available_actions"]
    assert client.post(path + "/controls", json={**command, "expected_control_revision": 1,
        "idempotency_key": "resume-orphaned"}).status_code == 202
    after = client.get(path).json()
    assert after["config_sha256"] == before["config_sha256"]
    assert after["budget"]["limit_microusd"] == before["budget"]["limit_microusd"]
    assert len(resumed) == 2
    owner = runtime.claim_owner("active-worker")
    with db.conn:
        db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (started["execution_id"],))
        db.execute("UPDATE execution_state SET owner_epoch=? WHERE execution_id=?", (owner["epoch"], started["execution_id"]))
    assert "resume" not in client.get(path).json()["available_actions"]
    rejected = client.post(path + "/controls", json={**command, "expected_control_revision": 2,
        "idempotency_key": "resume-active"})
    assert rejected.status_code in {409, 422}
    assert runtime.get_execution(started["execution_id"])["control_revision"] == 2
    runtime.release(owner)
    db.close()
