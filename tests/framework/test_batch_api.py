"""Workbench batch commands use normal start checks and explicit membership."""
import hashlib

from fastapi.testclient import TestClient

from edara.framework.p1a.db import Database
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
            assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 0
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
        assert value['accounts'][0]['capacity'] == 1
        assert value['allocated_microusd'] == 1000
    assert not (tmp_path/'data'/'batch-registry.db').exists()
    assert hashlib.sha256((workspace/'research.db').read_bytes()).hexdigest() == original
