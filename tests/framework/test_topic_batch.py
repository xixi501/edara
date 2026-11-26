"""Durable batch admission reuses real Topic executions and static R2 budgets."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import BatchService, guard_execution, read_binding
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_dfs_entrypoints import config
from tests.framework.test_research_api import _legacy


class ManualWorkers(PolicyWorkerManager):
    """Pause only the thread boundary; startup and control use production R2."""
    def __init__(self):
        super().__init__()
        self.launches, self.alive = [], set()

    def _start_thread(self, workspace, run_id, execution_id):
        db = Database(workspace / 'research.db')
        try:
            runtime = RuntimeService(db.conn)
            guard_execution(db.conn, runtime.get_execution(execution_id))
            if run_id in self.alive:
                return
            owner = runtime.claim_owner('fixed-worker:' + run_id)
            runtime.start(execution_id, owner)
            runtime.release(owner)
            self.launches.append((str(workspace), run_id, execution_id))
            self.alive.add(run_id)
        finally:
            db.close()

    def active(self, run_id):
        return run_id in self.alive

    def finish(self, entry, status, result=None):
        db = Database(Path(entry['workspace']) / 'research.db')
        try:
            with execution_scope(db, kind='policy', execution_id=entry['execution_id']):
                RuntimeService(db.conn).finish(entry['execution_id'], status, result=result)
        finally:
            db.close()
        self.alive.discard(entry['policy_run_id'])


def _batch_config():
    from edara.framework.policy.runtime import freeze_runtime_config
    return freeze_runtime_config({
        **config(),
        'policy_protocol': 'tree-pipeline/v2',
        'engine': 'tree',
    })


def fixture_batch(tmp_path, *, count=3, maximum=2, workers=None):
    workers = workers or ManualWorkers()
    cfg = _batch_config()
    entries = [{'entry_id': 'topic-' + str(i), 'workspace': str(_legacy(tmp_path / ('topic-' + str(i)))),
        'allocation_microusd': 1000, 'config': deepcopy(cfg)} for i in range(count)]
    manifest = {'batch_id': 'fixed-batch', 'authorized_total_microusd': 1000 * count,
                'max_active_topics': maximum, 'entries': entries, 'accounts': [], 'resources': []}
    return BatchService(tmp_path / 'data' / 'batch-registry.db', worker_manager=workers), manifest, workers


@pytest.mark.parametrize('maximum',[1,2])
def test_admission_retained_across_waiting_until_terminal(tmp_path, maximum):
    batch, manifest, workers = fixture_batch(tmp_path,maximum=3)
    manifest['max_admitted_topics']=maximum
    batch.create(manifest,idempotency_key='admit')
    state=batch.tick(manifest['batch_id'])
    assert len(workers.launches)==maximum
    first=state['entries'][0]
    workers.finish(first,'waiting',{'status':'shared_capacity_wait'})
    state=batch.tick(manifest['batch_id'])
    assert len(workers.launches)==maximum
    assert state['entries'][0]['admitted']
    batch.control(manifest['batch_id'],first['entry_id'],'resume',idempotency_key='resume-original')
    state=batch.tick(manifest['batch_id'])
    first=state['entries'][0]
    workers.finish(first,'completed',{'status':'inconclusive'})
    state=batch.tick(manifest['batch_id'])
    assert len(workers.launches)==maximum+2
    assert not state['entries'][0]['admitted']


def test_explicit_three_topic_queue_waiting_independence_and_first_ready_terminal(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path)
    before = batch.create(manifest, idempotency_key='create')
    assert [entry['status'] for entry in before['entries']] == ['queued'] * 3
    assert workers.launches == []
    started = batch.tick(manifest['batch_id'])
    assert len(workers.launches) == 2
    assert started['entries'][2]['execution_id'] is None
    waiting = started['entries'][0]
    workers.finish(waiting, 'waiting', {'status': 'needs_resources'})
    progressed = batch.tick(manifest['batch_id'])
    assert len(workers.launches) == 3
    assert progressed['entries'][0]['status'] == 'waiting'
    assert progressed['entries'][2]['status'] == 'running'
    ready = progressed['entries'][1]
    workers.finish(ready, 'completed', {'status': 'preparation_ready', 'preparation_id': 'fixed-ready'})
    restored = BatchService(batch.path, worker_manager=workers)
    for _ in range(2):
        state = restored.tick(manifest['batch_id'])
    assert state['entries'][1]['status'] == 'preparation_ready'
    assert len(workers.launches) == 3
    with pytest.raises(FrameworkError) as error:
        restored.control(manifest['batch_id'], ready['entry_id'], 'resume', idempotency_key='do-not-restart-ready')
    assert error.value.code == 'execution_terminal'
    assert state['entries'][1]['deliverables'][0]['preparation_id'] == 'fixed-ready'


def test_capacity_is_configurable_above_two_and_create_replay_is_read_only(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=4, maximum=3)
    first = batch.create(manifest, idempotency_key='create')
    assert batch.create(manifest, idempotency_key='create') == first
    started = batch.tick(manifest['batch_id'])
    assert len(workers.launches) == 3
    assert started['entries'][3]['execution_id'] is None
    changed = deepcopy(manifest); changed['max_active_topics'] = 4
    with pytest.raises(FrameworkError) as conflict:
        batch.create(changed, idempotency_key='create')
    assert conflict.value.code in {'idempotency_conflict', 'batch_topic_reserved'}


def test_allocations_and_preexisting_scope_are_exact_without_new_grants(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=1)
    path = Path(manifest['entries'][0]['workspace']) / 'research.db'
    db = Database(path); runtime = RuntimeService(db.conn); runtime.initialize()
    runtime.open_budget(1000, idempotency_key='original-budget')
    grants = [tuple(item) for item in db.conn.execute('SELECT * FROM execution_grants')]
    bad = deepcopy(manifest); bad['authorized_total_microusd'] = 999
    with pytest.raises(FrameworkError) as over:
        batch.create(bad, idempotency_key='over')
    assert over.value.code == 'batch_allocation_exceeded'
    mismatch = deepcopy(manifest); mismatch['entries'][0]['allocation_microusd'] = 900
    mismatch['entries'][0]['config']['budget_microusd'] = 900
    with pytest.raises(FrameworkError) as wrong:
        batch.create(mismatch, idempotency_key='wrong')
    assert wrong.value.code == 'batch_allocation_conflict'
    batch.create(manifest, idempotency_key='valid')
    batch.tick()
    assert [tuple(item) for item in db.conn.execute('SELECT * FROM execution_grants')] == grants
    with pytest.raises(FrameworkError) as increase:
        runtime.grant('topic', 1, idempotency_key='no-transfer')
    assert increase.value.code == 'batch_static_allocation'
    db.close()


def test_other_batch_or_registry_cannot_reenroll_same_topic(tmp_path):
    batch, manifest, _ = fixture_batch(tmp_path, count=1)
    batch.create(manifest, idempotency_key='first')
    alternate = {**manifest, 'batch_id': 'another-batch'}
    for service in (batch, BatchService(tmp_path / 'other-data' / 'batch-registry.db')):
        with pytest.raises(FrameworkError) as error:
            service.create(alternate, idempotency_key='second')
        assert error.value.code == 'batch_topic_reserved'


def test_existing_paused_case_is_not_enrolled_or_resumed(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=1)
    path = Path(manifest['entries'][0]['workspace']) / 'research.db'
    db = Database(path); runtime = RuntimeService(db.conn); runtime.initialize()
    old = runtime.submit({'kind': 'policy'}, idempotency_key='historical', budget_microusd=1000, config={'mode': 'fake'})
    runtime.control(old['execution_id'], 'pause', expected_control_revision=0, idempotency_key='historical-pause')
    before = list(db.conn.iterdump())
    with pytest.raises(FrameworkError) as error:
        batch.create(manifest, idempotency_key='must-not-enroll')
    assert error.value.code == 'batch_topic_busy'
    assert list(db.conn.iterdump()) == before
    assert not batch.path.exists() and workers.launches == []
    db.close()


def test_submission_lost_receipt_recovers_original_execution_and_budget(tmp_path):
    class LostReceipt(ManualWorkers):
        def start(self, *args, **kwargs):
            value = super().start(*args, **kwargs)
            if not getattr(self, 'lost', False):
                self.lost = True
                raise FrameworkError('fixture_receipt_lost', 'Submission committed before caller receipt')
            return value
    workers = LostReceipt()
    batch, manifest, _ = fixture_batch(tmp_path, count=1, workers=workers)
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])
    restored = BatchService(batch.path, worker_manager=workers)
    second = restored.tick(manifest['batch_id'])
    assert second['entries'][0]['execution_id'] == first['entries'][0]['execution_id']
    assert len(workers.launches) == 1
    with sqlite3.connect(Path(manifest['entries'][0]['workspace']) / 'research.db') as conn:
        assert conn.execute('SELECT COUNT(*) FROM execution_state').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM execution_grants').fetchone()[0] == 1


def test_pause_queued_entry_and_explicit_resume_keep_original_execution(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=2, maximum=1)
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    batch.control(manifest['batch_id'], 'topic-1', 'pause', idempotency_key='pause-queued', reason='Hold this Topic')
    workers.finish(first, 'waiting', {'status': 'needs_user_decision'})
    batch.tick()
    assert len(workers.launches) == 1
    batch.control(manifest['batch_id'], 'topic-1', 'resume', idempotency_key='resume-queued', reason='Continue this Topic')
    resumed = batch.tick(manifest['batch_id'])
    assert len(workers.launches) == 2
    assert resumed['entries'][0]['execution_id'] == first['execution_id']
    assert resumed['entries'][0]['status'] == 'waiting'
    assert resumed['entries'][1]['status'] == 'running'


def test_normal_start_and_resume_cannot_bypass_batch_slot_but_local_response_can_publish(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=2, maximum=1)
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    workspace = Path(first['workspace'])
    with pytest.raises(FrameworkError) as fresh:
        workers.start(workspace, config(), idempotency_key='unbound-new-start')
    assert fresh.value.code == 'batch_topic_reserved'
    workers.finish(first, 'waiting', {'status': 'needs_resources'})
    batch.tick()
    db = Database(workspace / 'research.db'); runtime = RuntimeService(db.conn)
    try:
        with execution_scope(db, kind='research_response', config={'mode': 'local'}, source='human', actor='user'):
            pass
        with pytest.raises(FrameworkError) as forged:
            runtime.submit({'kind': 'policy'}, idempotency_key='not-local-policy', config={'mode': 'local'})
        assert forged.value.code == 'runtime_local_only'
        execution = runtime.get_execution(first['execution_id'])
        runtime.control(first['execution_id'], 'resume', expected_control_revision=execution['control_revision'], idempotency_key='ordinary-resume')
        workers.resume_execution(workspace, runtime.get_execution(first['execution_id']))
        assert len(workers.launches) == 2
        assert batch.snapshot(manifest['batch_id'])['entries'][0]['status'] == 'queued'
    finally:
        db.close()


def test_read_binding_and_snapshot_never_write_or_initialize(tmp_path):
    batch, manifest, _ = fixture_batch(tmp_path, count=1)
    assert batch.list() == [] and not batch.path.exists()
    batch.create(manifest, idempotency_key='create')
    path = Path(manifest['entries'][0]['workspace']) / 'research.db'
    with sqlite3.connect(path) as conn:
        binding = json.loads(conn.execute("SELECT result_json FROM execution_commands WHERE kind='batch_topic_binding'").fetchone()[0])
        before = list(conn.iterdump())
        bound = read_binding(binding, workspace=path.parent)
        assert bound['entry']['workspace'] == str(path.parent)
        assert batch.snapshot(manifest['batch_id']) == batch.list()[0]
        assert list(conn.iterdump()) == before


def test_interrupted_run_restarts_same_execution_without_reopening_budget(tmp_path):
    batch, manifest, workers = fixture_batch(tmp_path, count=1)
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    workers.alive.clear()
    restored = BatchService(batch.path, worker_manager=workers)
    again = restored.tick(manifest['batch_id'])['entries'][0]
    assert again['execution_id'] == first['execution_id']
    assert len(workers.launches) == 2
    with sqlite3.connect(Path(first['workspace']) / 'research.db') as conn:
        assert conn.execute('SELECT COUNT(*) FROM execution_state').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM execution_grants').fetchone()[0] == 1


def test_control_lost_receipt_replays_original_control_revision(tmp_path, monkeypatch):
    batch, manifest, workers = fixture_batch(tmp_path, count=1)
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    original, called = RuntimeService.control, []
    def lose(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if not called:
            called.append(True)
            raise FrameworkError('fixture_receipt_lost', 'Control committed without its caller receipt')
        return result
    monkeypatch.setattr(RuntimeService, 'control', lose)
    with pytest.raises(FrameworkError, match='caller receipt'):
        batch.control(manifest['batch_id'], first['entry_id'], 'pause', idempotency_key='pause-once', reason='Pause this Topic')
    restored = BatchService(batch.path, worker_manager=workers)
    receipt = restored.control(manifest['batch_id'], first['entry_id'], 'pause', idempotency_key='pause-once', reason='Pause this Topic')
    assert receipt['entries'][0]['status'] == 'paused'
    assert receipt['entries'][0]['control_revision'] == 1
    with sqlite3.connect(Path(first['workspace']) / 'research.db') as conn:
        assert conn.execute('SELECT COUNT(*) FROM execution_control_events').fetchone()[0] == 1


def test_unknown_original_operation_keeps_hold_while_another_topic_runs(tmp_path):
    from tests.framework.test_execution_operations import _prepare
    from tests.framework.test_p1a_live_ledger import _profile
    batch, manifest, workers = fixture_batch(tmp_path, count=2, maximum=1)
    manifest['authorized_total_microusd'] = 2_000_000
    for entry in manifest['entries']:
        entry['allocation_microusd'] = entry['config']['budget_microusd'] = 1_000_000
        entry['config']['p2_model_config'] = _profile().model_dump(mode='json')
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    db = Database(Path(first['workspace']) / 'research.db')
    try:
        with execution_scope(db, kind='policy', execution_id=first['execution_id']):
            operations, _ = _prepare(db, identity='original-unknown')
            operations.claim('original-unknown')
            operations.record_failure('original-unknown', 1, FrameworkError('transport_lost', 'Fixed lost remote receipt'))
            RuntimeService(db.conn).finish(first['execution_id'], 'waiting', result={'status': 'outcome_unknown'})
        workers.alive.discard(first['policy_run_id'])
        held = RuntimeService(db.conn).budget()['unknown_hold_microusd']
        assert held > 0
        for _ in range(2):
            state = batch.tick(manifest['batch_id'])
        assert state['entries'][0]['status'] == 'waiting'
        assert state['entries'][1]['status'] == 'running'
        assert len(workers.launches) == 2
        assert len(operations.get('original-unknown')['attempts']) == 1
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] == held
    finally:
        db.close()


@pytest.mark.parametrize('count', [1, 2])
def test_authorized_closed_unknown_resumes_original_batch_and_retains_fee(tmp_path, count):
    import base64
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.providers import resilience
    from tests.framework.test_execution_operations import _prepare, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    batch, manifest, workers = fixture_batch(tmp_path, count=count, maximum=1)
    manifest['max_admitted_topics'] = 1
    manifest['authorized_total_microusd'] = count * 1_000_000
    recovery_policy = {
        'model_transport': {**deepcopy(resilience.DEFAULT_MODEL), 'backoff_seconds': [0, 0], 'jitter_fraction': 0},
        'core_review_completion': deepcopy(resilience.DEFAULT_REVIEW),
    }
    for item in manifest['entries']:
        item['allocation_microusd'] = item['config']['budget_microusd'] = 1_000_000
        item['config']['recovery_policy'] = deepcopy(recovery_policy)
        item['config']['p2_model_config'] = _profile().model_dump(mode='json')
    batch.create(manifest, idempotency_key='create')
    first = batch.tick(manifest['batch_id'])['entries'][0]
    db = Database(Path(first['workspace']) / 'research.db')
    try:
        with execution_scope(db, kind='policy', execution_id=first['execution_id']):
            operations, prepared = _prepare(db, identity='transient-http')
            operations.claim('transient-http')
            http_500 = RawModelResponse(
                status_code=500, headers={}, request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps({'error': {'code': 'internal_error', 'message': 'Transient'}}).encode()).decode(),
            )
            operations.capture_raw('transient-http', 1, http_500)
            operations.record_failure('transient-http', 1, FrameworkError('provider_http_error', 'HTTP 500'))
            RuntimeService(db.conn).finish(first['execution_id'], 'waiting')
        workers.alive.discard(first['policy_run_id'])
        held = RuntimeService(db.conn).budget()['unknown_hold_microusd']
        assert held > 0
        grants = [tuple(r) for r in db.conn.execute('SELECT * FROM execution_grants')]
        assert resilience.preview(db.conn, first['execution_id'])['applicable'] is False
        with pytest.raises(FrameworkError, match='providers.resilience'):
            resilience.apply(db.conn, first['execution_id'], expected_preview_id='x', expected_control_revision=0,
                             idempotency_key='retired', reason='Retired')
        batch.control(manifest['batch_id'], first['entry_id'], 'resume', idempotency_key='resilience-resume')
        state = batch.tick(manifest['batch_id'])
        assert len(workers.launches) == 2
        assert state['entries'][0]['execution_id'] == first['execution_id']
        assert not state['entries'][0]['transport_dispatch_blockers']
        if count == 2:
            assert state['entries'][1]['execution_id'] is None
        assert len(operations.get('transient-http')['attempts']) == 1
        with execution_scope(db, kind='policy', execution_id=first['execution_id']):
            operations.clock = lambda: 1000
            operations.retry_state('transient-http', schedule=True)
            operations.clock = lambda: 2000
            assert operations.claim('transient-http')['attempt_number'] == 2
            operations.capture_raw('transient-http', 2, _raw(prepared))
            operations.process_saved('transient-http')
            RuntimeService(db.conn).finish(first['execution_id'], 'waiting')
        workers.alive.discard(first['policy_run_id'])
        batch.control(manifest['batch_id'], first['entry_id'], 'resume', idempotency_key='resume-after-receipt')
        batch.tick(manifest['batch_id'])
        batch.tick(manifest['batch_id'])
        assert len(workers.launches) == 3  # Retained fees do not strand later work.
        assert len(operations.get('transient-http')['attempts']) == 2
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] == held
        assert [tuple(r) for r in db.conn.execute('SELECT * FROM execution_grants')] == grants
    finally:
        db.close()


def test_shared_registration_failure_does_not_reserve_topics(tmp_path, monkeypatch):
    from edara.framework.execution import shared_capacity
    batch, manifest, _ = fixture_batch(tmp_path, count=1)
    original = shared_capacity.register_manifest
    def reject(*args):
        raise FrameworkError('shared_capacity_conflict', 'Fixed conflicting account capacity')
    monkeypatch.setattr(shared_capacity, 'register_manifest', reject)
    with pytest.raises(FrameworkError, match='account capacity'):
        batch.create(manifest, idempotency_key='create')
    with sqlite3.connect(batch.path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM batch_entries').fetchone()[0] == 0
    with sqlite3.connect(Path(manifest['entries'][0]['workspace']) / 'research.db') as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='batch_topic_binding'").fetchone() is None
    monkeypatch.setattr(shared_capacity, 'register_manifest', original)
    assert batch.create(manifest, idempotency_key='create')['entries'][0]['status'] == 'queued'


def test_definite_unstarted_failure_waits_and_releases_topic_capacity(tmp_path):
    class UnavailableWorker(ManualWorkers):
        def start(self, workspace, *args, **kwargs):
            if workspace.parent.name == 'topic-0':
                raise FrameworkError('fixed_worker_unavailable', 'Explicit startup dependency is unavailable')
            return super().start(workspace, *args, **kwargs)
    workers = UnavailableWorker()
    batch, manifest, _ = fixture_batch(tmp_path, count=2, maximum=1, workers=workers)
    batch.create(manifest, idempotency_key='create')
    for _ in range(2):
        result = batch.tick(manifest['batch_id'])
    assert result['entries'][0]['status'] == 'waiting' and result['entries'][0]['execution_id'] is None
    assert result['entries'][1]['status'] == 'running' and len(workers.launches) == 1


def test_original_saved_raw_recovery_is_local_and_cannot_dispatch_new_effect(tmp_path):
    from edara.framework.experiments.effects import EffectService
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import _prepare, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    batch, manifest, workers = fixture_batch(tmp_path, count=1)
    manifest['authorized_total_microusd'] = 1_000_000
    entry = manifest['entries'][0]
    entry['allocation_microusd'] = entry['config']['budget_microusd'] = 1_000_000
    entry['config']['p2_model_config'] = _profile().model_dump(mode='json')
    batch.create(manifest, idempotency_key='create')
    active = batch.tick(manifest['batch_id'])['entries'][0]
    db = Database(Path(active['workspace']) / 'research.db')
    try:
        runtime = RuntimeService(db.conn)
        with execution_scope(db, kind='policy', execution_id=active['execution_id']):
            operations, prepared = _prepare(db, identity='saved-original')
            operations.claim('saved-original')
            operations.capture_raw('saved-original', 1, _raw(prepared))
            runtime.finish(active['execution_id'], 'waiting', result={'status': 'local_output_recovery'})
        workers.alive.discard(active['policy_run_id'])
        original = operations.get('saved-original')
        command = {'kind': 'operation_reconciliation', 'operation_id': original['operation_id'],
            'expected_request_hash': original['request_hash'], 'evidence': {'kind': 'saved_raw', 'raw_id': original['raw']['raw_id']}}
        recovery = runtime.submit(command, idempotency_key='recover-original', source='human', budget_microusd=0, config={'mode': 'recovery'})
        with execution_scope(db, kind='operation_reconciliation', execution_id=recovery['execution_id']):
            job = start_job(db, kind='operation_reconciliation', phase='execution_recovery', payload=command)
            result = operations.reconcile_evidence(original['operation_id'], command['evidence'], job_id=job)
            assert result['result'] == {'answer': 'fixture'}
            effects = EffectService(db.conn); effects.initialize()
            effects.prepare('forbidden-effect', job_id=job, kind='environment_probe', request={'probe': 'fixed'}, quote_microusd=0)
            with pytest.raises(FrameworkError) as blocked:
                effects.claim('forbidden-effect', job_id=job)
            assert blocked.value.code == 'runtime_recovery_only'
            assert effects.get('forbidden-effect')['attempts'] == []
        assert len(operations.get('saved-original')['attempts']) == 1
        assert runtime.budget()['outstanding_hold_microusd'] == 0
        with pytest.raises(FrameworkError) as invented:
            runtime.submit({**command, 'evidence': {'kind': 'saved_raw', 'raw_id': 'not-saved'}}, idempotency_key='wrong-recovery',
                           source='human', config={'mode': 'recovery'})
        assert invented.value.code == 'batch_topic_reserved'
    finally:
        db.close()


def test_admission_pause_drains_before_release_and_resume_reuses_identity(tmp_path):
    batch, manifest, workers=fixture_batch(tmp_path,count=2,maximum=2)
    manifest['max_admitted_topics']=1
    batch.create(manifest,idempotency_key='admission-pause')
    first=batch.tick(manifest['batch_id'])['entries'][0]
    batch.control(manifest['batch_id'],first['entry_id'],'pause',idempotency_key='pause-active')
    draining=batch.tick(manifest['batch_id'])
    assert draining['entries'][0]['admitted'] and len(workers.launches)==1
    workers.alive.discard(first['policy_run_id'])
    state=batch.tick(manifest['batch_id'])
    assert not state['entries'][0]['admitted'] and len(workers.launches)==2
    assert state['entries'][0]['status']=='paused'
    second=state['entries'][1]
    workers.finish(second,'completed',{'status':'inconclusive'})
    batch.control(manifest['batch_id'],first['entry_id'],'resume',idempotency_key='resume-active')
    resumed=batch.tick(manifest['batch_id'])
    assert resumed['entries'][0]['execution_id']==first['execution_id']
    assert resumed['entries'][0]['admitted'] and len(workers.launches)==3
