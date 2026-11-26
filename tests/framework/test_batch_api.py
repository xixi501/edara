"""Workbench batch commands use normal start checks and explicit membership."""
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import BatchService
from edara.framework.p1a.db import Database
from edara.framework.ui.policy_worker import PolicyWorkerManager
from edara.framework.ui.server import create_app
from tests.framework.test_dfs_entrypoints import config
from tests.framework.test_research_api import _legacy


def test_batch_get_does_not_create_registry_or_change_mounted_topics(tmp_path):
    workspace = _legacy(tmp_path/'old')
    database = workspace/'research.db'
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    root = tmp_path/'data'
    with TestClient(create_app([workspace], data_root=root)) as client:
        response = client.get('/api/batches')
        assert response.status_code == 200 and response.json() == {'batches': [], 'writable': True}
    assert not (root/'batch-registry.db').exists()
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_batch_http_replay_controls_only_explicit_topics_and_preserves_allocations(tmp_path, monkeypatch):
    workspaces = [_legacy(tmp_path/str(i)) for i in range(3)]
    untouched = hashlib.sha256((workspaces[2]/'research.db').read_bytes()).hexdigest()
    app = create_app(workspaces, data_root=tmp_path/'data', policy_defaults=config())
    starts, active = [], set()
    manager = app.state.policy_workers
    def start(workspace, run, execution):
        starts.append((str(workspace), run, execution))
        active.add(run)
    monkeypatch.setattr(manager, '_start_thread', start)
    monkeypatch.setattr(manager, 'active', lambda run: run in active)
    from edara.framework.execution.batch import BatchService
    monkeypatch.setattr(BatchService, 'start', lambda self: None)
    with TestClient(app) as client:
        runs = {item['workspace']: item['run_id'] for item in client.get('/api/runs').json()['runs']}
        request = {'batch_id': 'explicit-batch', 'idempotency_key': 'create-batch',
            'authorized_total_microusd': 2000, 'max_active_topics': 1,
            'entries': [{'entry_id': 'topic-'+str(i), 'run_id': runs[str(path)], 'allocation_microusd': 1000, 'mode': 'fake'}
                        for i, path in enumerate(workspaces[:2])]}
        first = client.post('/api/batches', json=request)
        assert first.status_code == 202, first.text
        again = client.post('/api/batches', json=request)
        assert again.status_code == 202, again.text
        state = client.get('/api/batches/explicit-batch').json()
        assert len(state['entries']) == 2 and len(starts) == 1
        assert {e['run_id'] for e in state['entries']} == {runs[str(p)] for p in workspaces[:2]}
        original_execution = starts[0][2]
        result = client.post('/api/batches/explicit-batch/entries/topic-0/control', json={
            'action': 'pause', 'idempotency_key': 'pause-first', 'reason': 'Pause only this explicit entry'})
        assert result.status_code == 200, result.text
        assert len(starts) == 2
        repeated = client.post('/api/batches/explicit-batch/entries/topic-0/control', json={
            'action': 'pause', 'idempotency_key': 'pause-first', 'reason': 'Pause only this explicit entry'})
        assert repeated.status_code == 200 and len(starts) == 2
        state = client.get('/api/batches/explicit-batch').json()
        assert state['entries'][0]['execution_id'] == original_execution
        assert all(e['budget']['limit_microusd'] == 1000 for e in state['entries'])
        assert state['entries'][0]['desired_control'] == 'pause'
    assert hashlib.sha256((workspaces[2]/'research.db').read_bytes()).hexdigest() == untouched
    for path in workspaces[:2]:
        db = Database(path/'research.db')
        try:
            assert db.fetchone('SELECT COUNT(*) n FROM execution_state')['n'] == 1
            from edara.framework.execution.store import has_table
            assert (not has_table(db.conn, 'execution_operations')) or db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == 0
        finally:
            db.close()


def test_batch_http_rejects_static_budget_overallocation_before_enrollment(tmp_path, monkeypatch):
    workspace = _legacy(tmp_path/'one')
    app = create_app([workspace], data_root=tmp_path/'data', policy_defaults=config())
    monkeypatch.setattr(app.state.policy_workers, '_start_thread', lambda *a: (_ for _ in ()).throw(AssertionError('must not launch')))
    with TestClient(app) as client:
        run = client.get('/api/runs').json()['runs'][0]['run_id']
        response = client.post('/api/batches', json={'batch_id': 'over', 'idempotency_key': 'over',
            'authorized_total_microusd': 999, 'entries': [{'entry_id': 'one', 'run_id': run, 'allocation_microusd': 1000, 'mode': 'fake'}]})
        assert response.status_code == 422 and response.json()['detail']['code'] == 'batch_allocation_exceeded'
    assert not (tmp_path/'data'/'batch-registry.db').exists()


def test_shared_capacity_preview_uses_explicit_profiles_and_is_read_only(tmp_path):
    from tests.framework.test_p1a_live_ledger import _profile
    workspace = _legacy(tmp_path/'one')
    profile = _profile().model_dump(mode='json')
    app = create_app([workspace], data_root=tmp_path/'data', policy_defaults={**config(),
        'policy_model_config': profile, 'p2_model_config': {**profile, 'profile_id': 'second-role'}})
    original = hashlib.sha256((workspace/'research.db').read_bytes()).hexdigest()
    with TestClient(app) as client:
        run = client.get('/api/runs').json()['runs'][0]['run_id']
        request = {'batch_id': 'preview', 'idempotency_key': 'preview-only', 'authorized_total_microusd': 1000,
            'entries': [{'entry_id': 'one', 'run_id': run, 'allocation_microusd': 1000, 'mode': 'fake'}]}
        response = client.post('/api/batches/preview', json=request)
        assert response.status_code == 200, response.text
        value = response.json()
        assert value['started'] is False and len(value['accounts']) == 1
        assert value['accounts'][0]['account_id'] == profile['account_id']
        assert value['accounts'][0]['capacity'] == 6
        assert value['allocated_microusd'] == 1000
    assert not (tmp_path/'data'/'batch-registry.db').exists()
    assert hashlib.sha256((workspace/'research.db').read_bytes()).hexdigest() == original


@pytest.mark.parametrize("ro_mode", ["marker_chmod", "external_data_root"])
def test_batch_preview_and_create_reject_readonly_workspace_with_409(tmp_path, monkeypatch, ro_mode):
    writable_ws = _legacy(tmp_path / "writable")
    ro_ws = _legacy(tmp_path / "ro_ws")
    data_root = tmp_path / "data"
    data_root.mkdir()
    if ro_mode == "marker_chmod":
        (ro_ws / ".readonly").write_text("", encoding="utf-8")
        os.chmod(ro_ws / "research.db", 0o444)
        os.chmod(ro_ws, 0o555)
        (writable_ws / ".writable").write_text("", encoding="utf-8")
    else:
        # Both outside data_root, but writable_ws has .writable while ro_ws does not.
        (writable_ws / ".writable").write_text("", encoding="utf-8")

    try:
        writable_sha = hashlib.sha256((writable_ws / "research.db").read_bytes()).hexdigest()
        ro_sha = hashlib.sha256((ro_ws / "research.db").read_bytes()).hexdigest()

        app = create_app([writable_ws, ro_ws], data_root=data_root, policy_defaults=config())
        monkeypatch.setattr(
            app.state.policy_workers,
            "_start_thread",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not start worker")),
        )
        with TestClient(app) as client:
            runs = {item["workspace"]: item["run_id"] for item in client.get("/api/runs").json()["runs"]}
            ro_run_id = runs[str(ro_ws.resolve())]
            rw_run_id = runs[str(writable_ws.resolve())]

            single_req = {
                "batch_id": "ro-single",
                "idempotency_key": "ro-single-key",
                "authorized_total_microusd": 1000,
                "entries": [
                    {"entry_id": "ro-1", "run_id": ro_run_id, "allocation_microusd": 1000, "mode": "fake"}
                ],
            }
            mixed_req = {
                "batch_id": "ro-mixed",
                "idempotency_key": "ro-mixed-key",
                "authorized_total_microusd": 2000,
                "entries": [
                    {"entry_id": "rw-1", "run_id": rw_run_id, "allocation_microusd": 1000, "mode": "fake"},
                    {"entry_id": "ro-1", "run_id": ro_run_id, "allocation_microusd": 1000, "mode": "fake"},
                ],
            }

            for req in (single_req, mixed_req):
                prev_resp = client.post("/api/batches/preview", json=req)
                assert prev_resp.status_code == 409, prev_resp.text
                assert prev_resp.json()["detail"] == "Workspace is read-only"

                create_resp = client.post("/api/batches", json=req)
                assert create_resp.status_code == 409, create_resp.text
                assert create_resp.json()["detail"] == "Workspace is read-only"

        assert not (data_root / "batch-registry.db").exists()
        assert hashlib.sha256((writable_ws / "research.db").read_bytes()).hexdigest() == writable_sha
        assert hashlib.sha256((ro_ws / "research.db").read_bytes()).hexdigest() == ro_sha
    finally:
        if ro_mode == "marker_chmod":
            os.chmod(ro_ws, 0o755)
            os.chmod(ro_ws / "research.db", 0o644)


def test_batch_entry_control_rejects_newly_readonly_workspace_with_409(tmp_path, monkeypatch):
    ws = _legacy(tmp_path / "topic_ro_later")
    data_root = tmp_path / "data"
    data_root.mkdir()
    (ws / ".writable").write_text("", encoding="utf-8")

    app = create_app([ws], data_root=data_root, policy_defaults=config())
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *a, **kw: None)
    monkeypatch.setattr(BatchService, "start", lambda self: None)

    with TestClient(app) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        created = client.post(
            "/api/batches",
            json={
                "batch_id": "ctrl-ro",
                "idempotency_key": "ctrl-ro-create",
                "authorized_total_microusd": 1000,
                "entries": [{"entry_id": "e1", "run_id": run_id, "allocation_microusd": 1000, "mode": "fake"}],
            },
        )
        assert created.status_code == 202, created.text

        # Now freeze the workspace on disk and verify control_entry returns 409 without mutating research.db.
        (ws / ".readonly").write_text("", encoding="utf-8")
        before_sha = hashlib.sha256((ws / "research.db").read_bytes()).hexdigest()
        ctrl = client.post(
            "/api/batches/ctrl-ro/entries/e1/control",
            json={"action": "pause", "idempotency_key": "pause-ro", "reason": "Must be rejected on readonly"},
        )
        assert ctrl.status_code == 409, ctrl.text
        assert ctrl.json()["detail"] == "Workspace is read-only"
        assert hashlib.sha256((ws / "research.db").read_bytes()).hexdigest() == before_sha


def test_policy_worker_and_batch_service_reject_readonly_workspace(tmp_path):
    ro_ws = _legacy(tmp_path / "ro_direct")
    (ro_ws / ".readonly").write_text("", encoding="utf-8")
    before_sha = hashlib.sha256((ro_ws / "research.db").read_bytes()).hexdigest()

    manager = PolicyWorkerManager()
    with pytest.raises(FrameworkError) as worker_err:
        manager.start(ro_ws, {"mode": "fake", "budget_microusd": 1000}, idempotency_key="k-ro")
    assert worker_err.value.code == "readonly_workspace"

    with pytest.raises(FrameworkError) as thread_err:
        manager._start_thread(ro_ws, "policy-ro", "exec-ro")
    assert thread_err.value.code == "readonly_workspace"

    with pytest.raises(FrameworkError) as resume_err:
        manager.resume_execution(ro_ws, {"execution_id": "exec-ro", "command": {"kind": "policy", "policy_run_id": "policy-ro"}, "config": {}})
    assert resume_err.value.code == "readonly_workspace"

    data_root = tmp_path / "batch_data"
    service = BatchService(data_root / "batch-registry.db")
    manifest = {
        "batch_id": "direct-ro-batch",
        "authorized_total_microusd": 1000,
        "entries": [
            {
                "entry_id": "e1",
                "workspace": str(ro_ws),
                "allocation_microusd": 1000,
                "config": config(),
            }
        ],
    }
    with pytest.raises(FrameworkError) as batch_err:
        service.create(manifest, idempotency_key="direct-ro-key")
    assert batch_err.value.code == "readonly_workspace"
    assert not (data_root / "batch-registry.db").exists()
    assert hashlib.sha256((ro_ws / "research.db").read_bytes()).hexdigest() == before_sha

    # Verify BatchService.tick skips & marks newly read-only entries waiting without touching research.db.
    rw_ws = _legacy(tmp_path / "rw_then_ro")
    rw_manifest = {
        "batch_id": "tick-ro-batch",
        "authorized_total_microusd": 1000,
        "entries": [
            {
                "entry_id": "e1",
                "workspace": str(rw_ws),
                "allocation_microusd": 1000,
                "config": config(),
            }
        ],
    }
    service.create(rw_manifest, idempotency_key="tick-ro-key")
    (rw_ws / ".readonly").write_text("", encoding="utf-8")
    rw_sha = hashlib.sha256((rw_ws / "research.db").read_bytes()).hexdigest()

    snap = service.tick("tick-ro-batch")
    assert snap["entries"][0]["status"] == "waiting"
    assert snap["entries"][0]["wait_reason"] == "Workspace is read-only"
    assert hashlib.sha256((rw_ws / "research.db").read_bytes()).hexdigest() == rw_sha

    with pytest.raises(FrameworkError) as ctrl_err:
        service.control("tick-ro-batch", "e1", "pause", idempotency_key="ctrl-direct-ro", reason="blocked")
    assert ctrl_err.value.code == "readonly_workspace"
    assert hashlib.sha256((rw_ws / "research.db").read_bytes()).hexdigest() == rw_sha


@pytest.mark.parametrize("ro_mode", ["read_only_true", "external_data_root"])
def test_batch_entry_control_rejects_readonly_app_and_external_data_root_with_409(tmp_path, monkeypatch, ro_mode):
    ws = _legacy(tmp_path / f"topic_{ro_mode}")
    data_root = tmp_path / f"data_{ro_mode}"
    data_root.mkdir()
    batch_id = f"bc-{ro_mode}"
    BatchService(data_root / "batch-registry.db").create(
        {
            "batch_id": batch_id,
            "authorized_total_microusd": 1000,
            "entries": [
                {"entry_id": "e1", "workspace": str(ws), "allocation_microusd": 1000, "config": config()}
            ],
        },
        idempotency_key=f"seed-{ro_mode}",
    )
    before_sha = hashlib.sha256((ws / "research.db").read_bytes()).hexdigest()

    app = create_app(
        [ws],
        data_root=data_root,
        policy_defaults=config(),
        **({"read_only": True} if ro_mode == "read_only_true" else {}),
    )
    monkeypatch.setattr(
        app.state.policy_workers,
        "_start_thread",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not launch worker")),
    )

    with TestClient(app) as client:
        for action in ("pause", "resume"):
            ctrl = client.post(
                f"/api/batches/{batch_id}/entries/e1/control",
                json={
                    "action": action,
                    "idempotency_key": f"{ro_mode}-{action}",
                    "reason": "Must reject control on readonly workspace",
                },
            )
            assert ctrl.status_code == 409, ctrl.text
            assert ctrl.json()["detail"] == "Workspace is read-only"

    assert hashlib.sha256((ws / "research.db").read_bytes()).hexdigest() == before_sha


@pytest.mark.parametrize("ro_mode", ["read_only_true", "external_data_root"])
def test_batch_lifespan_recover_queue_does_not_mutate_readonly_workspace(tmp_path, monkeypatch, ro_mode):
    ws = _legacy(tmp_path / f"recover_{ro_mode}")
    data_root = tmp_path / f"recover_data_{ro_mode}"
    data_root.mkdir()
    batch_id = f"recover-{ro_mode}"
    BatchService(data_root / "batch-registry.db").create(
        {
            "batch_id": batch_id,
            "authorized_total_microusd": 1000,
            "entries": [
                {"entry_id": "e1", "workspace": str(ws), "allocation_microusd": 1000, "config": config()}
            ],
        },
        idempotency_key=f"recover-seed-{ro_mode}",
    )
    before_sha = hashlib.sha256((ws / "research.db").read_bytes()).hexdigest()

    app = create_app(
        [ws],
        data_root=data_root,
        policy_defaults=config(),
        **({"read_only": True} if ro_mode == "read_only_true" else {}),
    )
    monkeypatch.setattr(
        app.state.policy_workers,
        "_start_thread",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not launch worker")),
    )

    with TestClient(app) as client:
        if ro_mode == "read_only_true":
            assert app.state.batch_service is None
            detail = client.get(f"/api/batches/{batch_id}")
            assert detail.status_code == 200, detail.text
        else:
            import time
            assert app.state.batch_service is not None
            deadline = time.monotonic() + 3.0
            snap = None
            while time.monotonic() < deadline:
                detail = client.get(f"/api/batches/{batch_id}")
                assert detail.status_code == 200, detail.text
                snap = detail.json()
                if snap["entries"][0]["status"] == "waiting":
                    break
                time.sleep(0.05)
            assert snap is not None
            assert snap["entries"][0]["status"] == "waiting"
            assert snap["entries"][0]["wait_reason"] == "Workspace is read-only"

    assert hashlib.sha256((ws / "research.db").read_bytes()).hexdigest() == before_sha


def _prepare_uncheckpointed_wal_workspace(ws, *, shm_mode: str):
    """Leave a 0o755/0o644 WAL workspace with non-empty -wal and absent/stale -shm."""
    import sqlite3

    db_path = ws / "research.db"
    wal_path = ws / "research.db-wal"
    shm_path = ws / "research.db-shm"

    conn1 = sqlite3.connect(str(db_path))
    conn2 = sqlite3.connect(str(db_path))
    try:
        conn1.execute("PRAGMA journal_mode=WAL")
        conn1.execute("PRAGMA wal_autocheckpoint=0")
        conn1.execute("CREATE TABLE IF NOT EXISTS _wal_probe_marker (id INTEGER PRIMARY KEY, val TEXT)")
        conn1.execute("INSERT OR REPLACE INTO _wal_probe_marker VALUES (1, 'uncheckpointed-frame')")
        conn1.commit()
        assert wal_path.is_file() and wal_path.stat().st_size > 0
        db_bytes = db_path.read_bytes()
        wal_bytes = wal_path.read_bytes()
    finally:
        conn2.close()
        conn1.close()

    db_path.write_bytes(db_bytes)
    wal_path.write_bytes(wal_bytes)
    if shm_mode == "absent":
        shm_path.unlink(missing_ok=True)
    elif shm_mode == "stale":
        shm_path.write_bytes(b"\x00" * 32768)
        os.chmod(shm_path, 0o644)
    else:
        raise ValueError(f"Unknown shm_mode: {shm_mode}")

    os.chmod(db_path, 0o644)
    os.chmod(wal_path, 0o644)
    os.chmod(ws, 0o755)


def _sidecar_snapshot(ws):
    snap = {}
    for name in ("research.db", "research.db-wal", "research.db-shm"):
        p = ws / name
        if p.exists():
            st = p.stat()
            snap[name] = (True, st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        else:
            snap[name] = (False, None, None, None)
    return snap


@pytest.mark.parametrize("shm_mode", ["absent", "stale"])
def test_batch_readonly_true_uncheckpointed_wal_preserves_db_and_shm_files(tmp_path, monkeypatch, shm_mode):
    ws = _legacy(tmp_path / f"ro_true_wal_{shm_mode}")
    data_root = tmp_path / f"ro_true_data_{shm_mode}"
    data_root.mkdir()
    batch_id = f"ro-true-wal-{shm_mode}"
    BatchService(data_root / "batch-registry.db").create(
        {
            "batch_id": batch_id,
            "authorized_total_microusd": 1000,
            "entries": [
                {"entry_id": "e1", "workspace": str(ws), "allocation_microusd": 1000, "config": config()}
            ],
        },
        idempotency_key=f"seed-ro-true-{shm_mode}",
    )
    _prepare_uncheckpointed_wal_workspace(ws, shm_mode=shm_mode)
    before = _sidecar_snapshot(ws)

    app = create_app([ws], data_root=data_root, policy_defaults=config(), read_only=True)
    monkeypatch.setattr(
        app.state.policy_workers,
        "_start_thread",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not launch worker")),
    )

    with TestClient(app) as client:
        assert app.state.batch_service is None
        detail = client.get(f"/api/batches/{batch_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["entries"][0]["entry_id"] == "e1"

        for action in ("pause", "resume"):
            ctrl = client.post(
                f"/api/batches/{batch_id}/entries/e1/control",
                json={
                    "action": action,
                    "idempotency_key": f"ro-true-{shm_mode}-{action}",
                    "reason": "Must not mutate read-only WAL or shm",
                },
            )
            assert ctrl.status_code == 409, ctrl.text
            assert ctrl.json()["detail"] == "Workspace is read-only"

    assert _sidecar_snapshot(ws) == before


@pytest.mark.parametrize("mount_mode", ["mounted", "unmounted"])
@pytest.mark.parametrize("shm_mode", ["absent", "stale"])
def test_batch_external_data_root_uncheckpointed_wal_preserves_db_and_shm_files(
    tmp_path, monkeypatch, mount_mode, shm_mode
):
    import time

    ws = _legacy(tmp_path / f"ext_wal_{mount_mode}_{shm_mode}")
    data_root = tmp_path / f"ext_data_{mount_mode}_{shm_mode}"
    data_root.mkdir()
    batch_id = f"ext-wal-{mount_mode}-{shm_mode}"
    BatchService(data_root / "batch-registry.db").create(
        {
            "batch_id": batch_id,
            "authorized_total_microusd": 1000,
            "entries": [
                {"entry_id": "e1", "workspace": str(ws), "allocation_microusd": 1000, "config": config()}
            ],
        },
        idempotency_key=f"seed-ext-{mount_mode}-{shm_mode}",
    )
    _prepare_uncheckpointed_wal_workspace(ws, shm_mode=shm_mode)
    before = _sidecar_snapshot(ws)

    app_workspaces = [ws] if mount_mode == "mounted" else []
    app = create_app(app_workspaces, data_root=data_root, policy_defaults=config())
    monkeypatch.setattr(
        app.state.policy_workers,
        "_start_thread",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not launch worker")),
    )

    with TestClient(app) as client:
        assert app.state.batch_service is not None
        deadline = time.monotonic() + 3.0
        snap = None
        while time.monotonic() < deadline:
            detail = client.get(f"/api/batches/{batch_id}")
            assert detail.status_code == 200, detail.text
            snap = detail.json()
            if snap["entries"][0]["status"] == "waiting":
                break
            time.sleep(0.05)
        assert snap is not None
        assert snap["entries"][0]["status"] == "waiting"
        assert snap["entries"][0]["wait_reason"] == "Workspace is read-only"

        for action in ("pause", "resume"):
            ctrl = client.post(
                f"/api/batches/{batch_id}/entries/e1/control",
                json={
                    "action": action,
                    "idempotency_key": f"ext-{mount_mode}-{shm_mode}-{action}",
                    "reason": "Must not mutate external read-only WAL or shm",
                },
            )
            assert ctrl.status_code == 409, ctrl.text
            assert ctrl.json()["detail"] == "Workspace is read-only"

    assert _sidecar_snapshot(ws) == before
