"""Cross-Topic shared slots exercise actual R2 sends/claims with fixed transports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import BatchService
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.shared_capacity import SharedCapacity, model_gate, register_manifest, resume_ready
from edara.framework.experiments.effects import EffectService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.policy.entrypoints import start_job
from tests.framework.test_execution_operations import _raw, _proof
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_preparation_tools import policy


class ManualWorkers:
    def __init__(self):
        self.entries = {}
    def active(self, run_id):
        return False
    def start(self, workspace, config, *, idempotency_key):
        db = Database(Path(workspace) / 'research.db')
        try:
            runtime = RuntimeService(db.conn); runtime.initialize()
            entry = config['batch_binding']['entry_id']
            value = runtime.submit({'kind':'policy', 'policy_run_id':'fixed-' + entry}, config=config,
                budget_microusd=config['budget_microusd'], idempotency_key=idempotency_key)
            self.entries[entry] = {'workspace':Path(workspace), 'execution_id':value['execution_id'], 'config':value['config']}
            return value
        finally:
            db.close()
    def resume_execution(self, workspace, execution, *, batch_dispatch=False):
        entry = execution['config']['batch_binding']['entry_id']
        self.entries[entry] = {'workspace':Path(workspace), 'execution_id':execution['execution_id'], 'config':execution['config']}
        return execution


def batch(tmp_path, count=3, *, account_capacity=1, engine_capacity=1, workers=None,
          registry_path=None, batch_id='fixed-shared', recovery_policy=None):
    from edara.framework.policy.runtime import freeze_runtime_config
    registry = registry_path or tmp_path / 'registry.db'
    entries = []
    for number in range(count):
        workspace = tmp_path / ('topic-' + str(number)); workspace.mkdir(parents=True)
        Database(workspace / 'research.db').close()
        profile = _profile().model_copy(update={'account_id':'alias-' + str(number)})
        config = {'mode':'fake', 'authorization_scope':'research_preparation',
            'policy_protocol': 'tree-pipeline/v2', 'engine': 'tree',
            'recovery_policy':recovery_policy or {'confirmed_not_sent':{'enabled':False}},
            'research_tree':{'protocol':'priority-dfs/v1','completion_target':'preparation_ready'},
            'preparation':policy(), 'fixture_model_config':profile.model_dump(mode='json'),
            'experiment':{'endpoint':'unix:///shared.sock','image_id':'sha256:'+'a'*64,'environment_id':'fixed','cost_per_hour_microusd':0}}
        config = freeze_runtime_config(config)
        entries.append({'entry_id':str(number), 'workspace':str(workspace), 'allocation_microusd':100000, 'config':config})
    manifest = {'batch_id':batch_id, 'authorized_total_microusd':count*100000,
        'max_active_topics':count, 'entries':entries,
        'accounts':[{'account_id':'alias-'+str(number), 'base_url':'https://api.deepseek.com/',
            'credential_env':'DEEPSEEK_API_KEY', 'capacity':account_capacity} for number in range(count)],
        'resources':[{'resource_id':'engine','kind':'engine','identity':'unix:///shared.sock','capacity':engine_capacity},
                     {'resource_id':'builder','kind':'build','identity':'unix:///shared.sock#build','capacity':1},
                     {'resource_id':'gpu','kind':'gpu','identity':'unix:///shared.sock#gpu:GPU-fixed','capacity':1}]}
    workers = workers or ManualWorkers()
    service = BatchService(registry, workers)
    service.create(manifest, idempotency_key='create-' + batch_id)
    service.tick(batch_id)
    return service, workers, manifest


@contextmanager
def entry_scope(entry):
    db = Database(entry['workspace'] / 'research.db')
    try:
        with execution_scope(db, kind='policy', config=entry['config'], execution_id=entry['execution_id'], budget_microusd=100000):
            job = start_job(db, kind='shared-fixture', phase='fixture', payload={'slot':'original'}, reuse_terminal=True)
            yield db, job
    finally:
        db.close()


def model_call(entry):
    with entry_scope(entry) as (db, job):
        client = LiveModelClient(db, entry['config']['fixture_model_config'], budget_microusd=100000)
        return client.complete_json('Fixed source extraction', '{}', job_id=job, kind='atomize')


def sql(path, query, params=()):
    with sqlite3.connect(str(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(query, params)]


def test_alias_accounts_fifo_no_wait_hold_and_original_waiter_resumes_by_batch_tick(tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    service, workers, _ = batch(tmp_path)
    opened, release = threading.Event(), threading.Event()
    sent = []
    async def send(prepared, profile):
        sent.append(profile.account_id)
        if profile.account_id == 'alias-0':
            opened.set(); assert release.wait(10)
        return _raw(prepared, content='{"atoms":[],"statements":[]}', model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(model_call, workers.entries['0'])
        assert opened.wait(10)
        for number in ('1','2'):
            with pytest.raises(FrameworkError) as waiting:
                model_call(workers.entries[number])
            assert waiting.value.code == 'retry_waiting'
            dbpath = workers.entries[number]['workspace'] / 'research.db'
            assert sql(dbpath, 'SELECT * FROM execution_attempts') == []
            assert sql(dbpath, 'SELECT held_microusd FROM calls')[0]['held_microusd'] == 0
        release.set(); first.result(timeout=10)
    assert len(sent) == 1
    service.tick('fixed-shared')
    # The scheduler resumes only the FIFO head of a capacity wait.
    assert sql(workers.entries['1']['workspace']/'research.db', "SELECT status FROM jobs WHERE kind='execution_root'")[0]['status'] == 'queued'
    assert sql(workers.entries['2']['workspace']/'research.db', "SELECT status FROM jobs WHERE kind='execution_root'")[0]['status'] == 'waiting'
    model_call(workers.entries['1'])
    service.tick('fixed-shared')
    model_call(workers.entries['2'])
    assert sent == ['alias-0','alias-1','alias-2']
    assert len(sql(service.path, "SELECT * FROM sc_tickets WHERE phase='released'")) == 3
    assert len(sql(service.path, "SELECT * FROM sc_resources WHERE kind='account'")) == 1


def test_unknown_account_slot_survives_owner_exit_and_cannot_resend(tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    service, workers, _ = batch(tmp_path, count=2)
    sends = []
    async def send(prepared, profile):
        sends.append(profile.account_id)
        raise httpx.ReadTimeout('Fixed response was lost after dispatch')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with pytest.raises(FrameworkError) as unknown:
        model_call(workers.entries['0'])
    assert unknown.value.code == 'outcome_unknown'
    with pytest.raises(FrameworkError) as waiting:
        model_call(workers.entries['1'])
    assert waiting.value.code == 'retry_waiting'
    service.tick('fixed-shared')
    tickets = sql(service.path, 'SELECT * FROM sc_tickets ORDER BY sequence')
    assert [t['phase'] for t in tickets] == ['active','waiting']
    assert not resume_ready(workers.entries['1']['config']['batch_binding'], workers.entries['1']['execution_id'], workspace=workers.entries['1']['workspace'])
    assert len(sends) == 1
    assert sql(workers.entries['0']['workspace']/'research.db', 'SELECT transport_status FROM execution_attempts')[0]['transport_status'] == 'outcome_unknown'


def test_confirmed_not_sent_releases_shared_slot_without_refreshing_original_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    service, workers, _ = batch(tmp_path, count=2)
    sends = []
    async def send(prepared, profile):
        sends.append(profile.account_id)
        if profile.account_id == 'alias-0': raise _proof()
        return _raw(prepared, content='{"atoms":[],"statements":[]}', model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with pytest.raises(FrameworkError) as stopped:
        model_call(workers.entries['0'])
    assert stopped.value.code == 'not_sent_retry_exhausted'
    model_call(workers.entries['1'])
    assert sends == ['alias-0','alias-1']
    ticket = sql(service.path, 'SELECT * FROM sc_tickets ORDER BY sequence')[0]
    assert ticket['phase'] == 'released' and ticket['release_reason'] == 'confirmed_not_sent'
    assert len(sql(workers.entries['0']['workspace']/'research.db', 'SELECT * FROM execution_attempts')) == 1


def test_shared_429_cooldown_is_reconstructed_from_raw_even_after_release_receipt_loss(tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    service, workers, _ = batch(tmp_path, count=2)
    sends = []
    async def send(prepared, profile):
        sends.append(profile.account_id)
        raw = _raw(prepared, content='{"error":"rate limited"}', model=profile.model)
        return raw.model_copy(update={'status_code':429,'headers':{'Retry-After':'60'}})
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    original = SharedCapacity.cooldown
    def lost(*args, **kwargs):
        raise RuntimeError('Fixed crash after raw capture before shared cooldown publication')
    monkeypatch.setattr(SharedCapacity, 'cooldown', lost)
    with pytest.raises(RuntimeError):
        model_call(workers.entries['0'])
    monkeypatch.setattr(SharedCapacity, 'cooldown', original)
    with pytest.raises(FrameworkError) as waiting:
        model_call(workers.entries['1'])
    assert waiting.value.code == 'retry_waiting' and waiting.value.diagnostics['shared_capacity']['reason'] == 'account_cooldown'
    assert len(sends) == 1
    assert sql(service.path, 'SELECT until_time FROM sc_cooldowns')[0]['until_time'] > time.time()
    assert sql(service.path, 'SELECT phase FROM sc_tickets ORDER BY sequence')[0]['phase'] == 'released'


def test_unclaimed_shared_intent_recovers_same_operation_and_keeps_release_events(tmp_path):
    service, workers, _ = batch(tmp_path, count=2)
    entry = workers.entries['0']
    from edara.framework.domain.live import ModelProfile
    from edara.framework.providers.live import prepare_call
    from langchain_core.messages import SystemMessage, HumanMessage
    profile = ModelProfile.model_validate(entry['config']['fixture_model_config'])
    prepared = prepare_call(profile, [SystemMessage(content='system'), HumanMessage(content='user')], [], output_limit=4096)
    def prepare(db, job):
        operations = OperationService(db.conn); operations.initialize()
        operations.prepare('unclaimed-op', job_id=job, kind='fixture', profile=profile, prepared=prepared,
            request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
        return operations
    with entry_scope(entry) as (db, job):
        prepare(db, job)
        queue, binding, resources = model_gate(db.conn, job, profile.model_copy(update={'account_id':'alias-0'}))
        ticket = queue.acquire(db.conn, 'unclaimed-op', 1, resources, binding, job_id=job)
        RuntimeService(db.conn).finish(entry['execution_id'], 'waiting')
    # Owner left with an intent and no R2 attempt; recover the same identity.
    with sqlite3.connect(str(entry['workspace']/'research.db')) as conn:
        conn.row_factory = sqlite3.Row
        rt = RuntimeService(conn); state = rt.get_execution(entry['execution_id'])
        rt.control(entry['execution_id'], 'resume', expected_control_revision=state['control_revision'], idempotency_key='resume-unclaimed')
    with entry_scope(entry) as (db, job):
        queue, binding, resources = model_gate(db.conn, job, profile.model_copy(update={'account_id':'alias-0'}))
        assert queue.acquire(db.conn, 'unclaimed-op', 1, resources, binding, job_id=job) == ticket
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 0
        queue.release(db.conn, 'unclaimed-op', unclaimed=True)
    reasons = [r['reason'] for r in sql(service.path, 'SELECT * FROM sc_ticket_events ORDER BY sequence')]
    assert 'unclaimed_owner_left' in reasons and 'resume_unclaimed_attempt' in reasons and 'local_claim_refused' in reasons


def test_compute_engine_build_gpu_and_nested_verification_share_original_capacity(tmp_path):
    service, workers, _ = batch(tmp_path, count=2)
    first = workers.entries['0']
    held, release = threading.Event(), threading.Event()
    def builder():
        with entry_scope(first) as (db, job):
            effects = EffectService(db.conn); effects.initialize()
            effects.prepare('build', job_id=job, kind='environment_prepare', request={'recipe':{'gpu_devices':['GPU-fixed']}})
            effects.claim('build', job_id=job)
            held.set(); assert release.wait(10)
            effects.prepare('check', job_id=job, kind='docker', request={'program':{'commitment_id':'build','gpu_devices':['GPU-fixed']}})
            effects.claim('check', job_id=job)  # Child uses the parent's already-held group even with a FIFO waiter.
            effects.capture('check', {'status':'succeeded'}, cost_microusd=0)
            effects.capture('build', {'status':'succeeded'}, cost_microusd=0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(builder); assert held.wait(10)
        with pytest.raises(FrameworkError) as waiting:
            with entry_scope(workers.entries['1']) as (db, job):
                effects = EffectService(db.conn); effects.initialize()
                effects.prepare('other', job_id=job, kind='environment_probe', request={'gpu_devices':['GPU-fixed']})
                effects.claim('other', job_id=job)
        assert waiting.value.code == 'retry_waiting'
        release.set(); future.result(timeout=10)
    service.tick('fixed-shared')
    with entry_scope(workers.entries['1']) as (db, job):
        effects = EffectService(db.conn); effects.initialize()
        effects.prepare('other', job_id=job, kind='environment_probe', request={'gpu_devices':['GPU-fixed']})
        effects.claim('other', job_id=job)
        effects.capture('other', {'status':'succeeded'}, cost_microusd=0)
        attempts = db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']
        assert effects.claim('other', job_id=job)['status'] == 'received'
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == attempts
    assert len(sql(service.path, "SELECT * FROM sc_tickets WHERE phase='active'")) == 0


def test_configurable_account_capacity_three_and_raw_replay_do_not_requeue(tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    service, workers, _ = batch(tmp_path, account_capacity=3)
    barrier = threading.Barrier(3)
    lock = threading.Lock()
    concurrent, maximum, sends = 0, 0, []
    async def send(prepared, profile):
        nonlocal concurrent, maximum
        with lock:
            concurrent += 1; maximum = max(maximum, concurrent); sends.append(profile.account_id)
        barrier.wait(timeout=10)
        with lock: concurrent -= 1
        return _raw(prepared, content='{"atoms":[],"statements":[]}', model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    def run(entry):
        with entry_scope(entry) as (db, job):
            client = LiveModelClient(db, entry['config']['fixture_model_config'], budget_microusd=100000)
            original = client.complete_json('Fixed source extraction', '{}', job_id=job, kind='atomize')
            queue, binding, resources = model_gate(db.conn, job, client.profile)
            queue.cooldown(resources[0], 60)
            before = db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']
            assert client.complete_json('Fixed source extraction', '{}', job_id=job, kind='atomize') == original
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == before
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(run, workers.entries[str(n)]) for n in range(3)]
        for future in futures: future.result(timeout=15)
    assert maximum == 3 and len(sends) == 3
    assert len(sql(service.path, 'SELECT * FROM sc_tickets')) == 3


def test_actual_worker_threads_automatically_resume_only_dispatchable_capacity_wait(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from edara.framework.ui.policy_worker import PolicyWorkerManager
    from edara.framework.execution.context import current_context
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixed-http')
    opened, release = threading.Event(), threading.Event()
    sends = []
    async def send(prepared, profile):
        sends.append(profile.account_id)
        if profile.account_id == 'alias-0':
            opened.set(); assert release.wait(10)
        return _raw(prepared, content='{"atoms":[],"statements":[]}', model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    class FixedLoop:
        def __init__(self, workspace, config, execution_id):
            self.workspace, self.config, self.execution_id = workspace, config, execution_id
        def run(self):
            db = Database(Path(self.workspace) / 'research.db')
            try:
                with execution_scope(db, kind='policy', execution_id=self.execution_id):
                    assert current_context(db.conn)['execution_id'] == self.execution_id
                    job = start_job(db, kind='shared-fixture', phase='fixture', payload={'slot':'original'}, reuse_terminal=True)
                    client = LiveModelClient(db, self.config['fixture_model_config'], budget_microusd=100000)
                    client.complete_json('Fixed source extraction', '{}', job_id=job, kind='atomize')
                    RuntimeService(db.conn).finish(self.execution_id, 'completed', result={'status':'completed'})
            finally: db.close()
        def resume(self, execution_id):
            return self.run()
    def runtime_factory(workspace, config, execution_id=None):
        if config['fixture_model_config']['account_id'] == 'alias-1': assert opened.wait(10)
        return FixedLoop(workspace, config, execution_id)
    workers = PolicyWorkerManager(runtime_factory=runtime_factory)
    service, _, _ = batch(tmp_path, count=2, workers=workers)
    assert opened.wait(10)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        snapshot = service.snapshot('fixed-shared')
        if snapshot['entries'][1]['runtime_status'] == 'waiting': break
        time.sleep(.01)
    assert snapshot['entries'][1]['runtime_status'] == 'waiting'
    second_execution = snapshot['entries'][1]['execution_id']
    release.set()
    while time.monotonic() < deadline:
        snapshot = service.tick('fixed-shared')
        if all(e['runtime_status'] == 'completed' for e in snapshot['entries']): break
        time.sleep(.01)
    assert all(e['runtime_status'] == 'completed' for e in snapshot['entries']), snapshot
    assert snapshot['entries'][1]['execution_id'] == second_execution
    assert sends == ['alias-0','alias-1']
    assert len(sql(Path(snapshot['entries'][1]['workspace'])/'research.db', 'SELECT * FROM execution_attempts')) == 1


def test_unknown_compute_responsibility_survives_restart_until_original_raw(tmp_path):
    service, workers, _ = batch(tmp_path, count=2)
    with entry_scope(workers.entries['0']) as (db, job):
        effects = EffectService(db.conn); effects.initialize()
        effects.prepare('unknown-compute', job_id=job, kind='environment_probe', request={})
        effects.claim('unknown-compute', job_id=job)
        effects.fail_unknown('unknown-compute', 'Fixed external outcome is unavailable')
        RuntimeService(db.conn).finish(workers.entries['0']['execution_id'], 'waiting')
    with pytest.raises(FrameworkError) as waiting:
        with entry_scope(workers.entries['1']) as (db, job):
            effects = EffectService(db.conn); effects.initialize()
            effects.prepare('next-compute', job_id=job, kind='environment_probe', request={})
            effects.claim('next-compute', job_id=job)
    assert waiting.value.code == 'retry_waiting'
    assert not resume_ready(workers.entries['1']['config']['batch_binding'], workers.entries['1']['execution_id'])
    db = Database(workers.entries['0']['workspace']/'research.db')
    try:
        EffectService(db.conn).capture('unknown-compute', {'status':'succeeded','observation':'Recovered original fixed result'}, cost_microusd=0)
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 1
    finally: db.close()
    service.tick('fixed-shared')
    with entry_scope(workers.entries['1']) as (db, job):
        effects = EffectService(db.conn)
        effects.claim('next-compute', job_id=job)
        effects.capture('next-compute', {'status':'succeeded'}, cost_microusd=0)


def _process_fixed_claim(entry, output):
    """Child process uses only the real effect ledger, never a Docker/SSH client."""
    try:
        with entry_scope(entry) as (db, job):
            effects = EffectService(db.conn); effects.initialize()
            effects.prepare('process-effect', job_id=job, kind='environment_probe', request={})
            effects.claim('process-effect', job_id=job)
            effects.capture('process-effect', {'status':'succeeded','fixture':True}, cost_microusd=0)
        output.send({'status':'completed'})
    except FrameworkError as error:
        output.send({'status':error.code})
    finally:
        output.close()


def test_separate_process_obeys_same_engine_claim_and_recovers_original_wait_ticket(tmp_path):
    import multiprocessing
    service, workers, _ = batch(tmp_path, count=2)
    context = multiprocessing.get_context('spawn')
    def invoke():
        parent, child = context.Pipe(duplex=False)
        process = context.Process(target=_process_fixed_claim, args=(workers.entries['1'], child))
        process.start(); child.close()
        try:
            assert parent.poll(15), 'Fixed child process did not report its shared capacity result'
            result = parent.recv()
            process.join(15)
            assert not process.is_alive() and process.exitcode == 0
            return result
        finally:
            parent.close()
            if process.is_alive(): process.terminate(); process.join(5)
    with entry_scope(workers.entries['0']) as (db, job):
        effects = EffectService(db.conn); effects.initialize()
        effects.prepare('parent-effect', job_id=job, kind='environment_probe', request={})
        effects.claim('parent-effect', job_id=job)
        assert invoke()['status'] == 'retry_waiting'
        assert sql(workers.entries['1']['workspace']/'research.db', 'SELECT * FROM execution_attempts') == []
        effects.capture('parent-effect', {'status':'succeeded'}, cost_microusd=0)
    service.tick('fixed-shared')
    assert invoke()['status'] == 'completed'
    assert len(sql(workers.entries['1']['workspace']/'research.db', 'SELECT * FROM execution_attempts')) == 1


def test_two_batches_cannot_expand_shared_engine_or_account_capacity(tmp_path):
    first, first_workers, _ = batch(tmp_path/'first', count=1)
    second, second_workers, _ = batch(tmp_path/'second', count=1, registry_path=first.path, batch_id='second-batch')
    with entry_scope(first_workers.entries['0']) as (db, job):
        effects = EffectService(db.conn); effects.initialize()
        effects.prepare('batch-one-effect', job_id=job, kind='environment_prepare', request={})
        effects.claim('batch-one-effect', job_id=job)
        with pytest.raises(FrameworkError) as blocked:
            with entry_scope(second_workers.entries['0']) as (other, other_job):
                services = EffectService(other.conn); services.initialize()
                services.prepare('batch-two-effect', job_id=other_job, kind='environment_prepare', request={})
                services.claim('batch-two-effect', job_id=other_job)
        assert blocked.value.code == 'retry_waiting'
        effects.capture('batch-one-effect', {'status':'succeeded'}, cost_microusd=0)
    second.tick('second-batch')
    with entry_scope(second_workers.entries['0']) as (db, job):
        effects = EffectService(db.conn)
        effects.claim('batch-two-effect', job_id=job)
        effects.capture('batch-two-effect', {'status':'succeeded'}, cost_microusd=0)
    assert len(sql(first.path, "SELECT * FROM sc_resources WHERE kind='account'")) == 1
    with pytest.raises(FrameworkError) as conflict:
        register_manifest(first.path, {'accounts':[{'account_id':'another-alias','base_url':'https://api.deepseek.com',
            'credential_env':'DEEPSEEK_API_KEY','capacity':9}], 'resources':[]})
    assert conflict.value.code == 'shared_capacity_conflict'
    assert sql(first.path, "SELECT * FROM sc_aliases WHERE alias='account:another-alias'") == []


def test_authorized_closed_model_retry_releases_capacity_but_retains_fee(tmp_path, monkeypatch):
    import base64
    from copy import deepcopy
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.providers.resilience import DEFAULT_MODEL, DEFAULT_REVIEW
    recovery_policy = {
        'model_transport': {**deepcopy(DEFAULT_MODEL), 'backoff_seconds': [0, 0], 'jitter_fraction': 0},
        'core_review_completion': deepcopy(DEFAULT_REVIEW),
    }
    service, workers, _ = batch(tmp_path, count=1, recovery_policy=recovery_policy)
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        if len(sent) == 1:
            return RawModelResponse(
                status_code=500, headers={}, request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps({'error': {'code': 'internal_error', 'message': 'Transient'}}).encode()).decode(),
            )
        return _raw(prepared, content='{"atoms":[],"statements":[]}', model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-only')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    assert model_call(workers.entries['0']) == {'atoms': [], 'statements': []}
    assert len(sent) == 2
    tickets = sql(service.path, 'SELECT phase,release_reason FROM sc_tickets ORDER BY sequence')
    assert [x['phase'] for x in tickets] == ['released', 'released']
    assert tickets[0]['release_reason'] == 'raw_captured'
    holds = sql(workers.entries['0']['workspace'] / 'research.db', 'SELECT held_microusd FROM execution_attempts ORDER BY number')
    assert holds[0]['held_microusd'] > 0 and holds[1]['held_microusd'] == 0
