"""Persistent Topic scheduling over the existing Policy worker and R2 authority.

Adapt the retired batch launch journal and process lock, not its runner or
campaign ledger. This registry owns membership and slots, never expenditure.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager

from .read_scope import read_scope
from ..domain.contracts import FrameworkError
from ..storage.readonly import is_readonly_workspace, open_readonly_sqlite
from .service import LOCAL_KINDS, RuntimeControlError, RuntimeService, TERMINAL
from .store import canonical, digest, has_table, now, row, rows, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_manifests (
 batch_id TEXT PRIMARY KEY, manifest_sha256 TEXT NOT NULL, manifest_json TEXT NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batch_entries (
 batch_id TEXT NOT NULL, entry_id TEXT NOT NULL, workspace TEXT NOT NULL UNIQUE, ordinal INTEGER NOT NULL,
 execution_id TEXT, policy_run_id TEXT, status TEXT NOT NULL, desired_control TEXT NOT NULL,
 control_revision INTEGER NOT NULL DEFAULT 0, error TEXT,
 PRIMARY KEY(batch_id,entry_id));
CREATE TABLE IF NOT EXISTS batch_commands (
 command_key TEXT PRIMARY KEY, request_json TEXT NOT NULL, result_json TEXT);
CREATE TABLE IF NOT EXISTS batch_admissions (
 batch_id TEXT NOT NULL, entry_id TEXT NOT NULL, state TEXT NOT NULL,
 PRIMARY KEY(batch_id,entry_id));
CREATE TABLE IF NOT EXISTS batch_events (
 event_id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL, entry_id TEXT,
 kind TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""
_locks, _locks_guard = {}, threading.Lock()


def _path(value):
    path = Path(value)
    if not path.is_absolute():
        raise FrameworkError('batch_path_invalid', 'Batch storage and Topic paths must be explicit absolute paths')
    return path.resolve()


@contextmanager
def _connect(path, *, write=False, readonly_static: bool = False):
    path = _path(path)
    if write:
        if readonly_static:
            raise FrameworkError('readonly_workspace', 'Workspace is read-only')
        conn = sqlite3.connect(str(path), timeout=10)
        conn.row_factory = sqlite3.Row
    else:
        conn = open_readonly_sqlite(path, timeout=10.0, readonly_static=readonly_static)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def _scheduler_lock(path):
    """Serialize the short launch handoff across threads and processes."""
    name = str(path) + '.lock'
    with _locks_guard:
        lock = _locks.setdefault(name, threading.Lock())
    if not lock.acquire(blocking=False):
        yield False
        return
    handle = None
    try:
        handle = open(name, 'a+b')
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        if handle:
            handle.close()
        lock.release()


def topic_binding(conn):
    if has_table(conn, 'execution_commands'):
        saved = row(
            conn,
            "SELECT result_json FROM execution_commands WHERE idempotency_key='batch-topic-binding:singleton' AND kind='batch_topic_binding'",
        )
        if saved and saved.get('result_json'):
            return json.loads(saved['result_json'])
    saved = row(conn, 'SELECT binding_json FROM batch_topic_binding WHERE singleton=1') if has_table(conn, 'batch_topic_binding') else None
    return json.loads(saved['binding_json']) if saved else None


def read_binding(binding, *, workspace=None):
    if (not isinstance(binding, dict) or set(binding) != {'registry_path', 'batch_id', 'entry_id', 'manifest_sha256'}):
        raise FrameworkError('batch_binding_invalid', 'Use the exact frozen batch membership')
    path = _path(binding['registry_path'])
    if not path.is_file():
        raise FrameworkError('batch_registry_missing', 'The original shared registry is unavailable')
    with _connect(path) as conn:
        saved = row(conn, 'SELECT * FROM batch_manifests WHERE batch_id=?', (binding['batch_id'],)) if has_table(conn, 'batch_manifests') else None
        if not saved or saved['manifest_sha256'] != binding['manifest_sha256']:
            raise FrameworkError('batch_binding_invalid', 'The frozen manifest is unavailable or differs')
        manifest = json.loads(saved['manifest_json'])
        if digest(manifest) != saved['manifest_sha256']:
            raise FrameworkError('batch_binding_invalid', 'The immutable batch manifest changed')
        entry = next((entry for entry in manifest['entries'] if entry['entry_id'] == binding['entry_id']), None)
        if not entry or workspace is not None and _path(workspace) != _path(entry['workspace']):
            raise FrameworkError('batch_binding_invalid', 'The Topic differs from its explicit batch entry')
        return {'manifest': manifest, 'entry': entry, 'binding': dict(binding)}


def _start_key(binding):
    return 'batch:' + binding['batch_id'] + ':' + binding['entry_id']


def _expected_config(bound):
    return {**bound['entry']['config'], 'batch_binding': bound['binding']}


def _local_binding(conn, config):
    original = topic_binding(conn)
    supplied = config.get('batch_binding')
    if original != supplied and (original or supplied):
        raise RuntimeControlError('batch_topic_reserved', 'This Topic belongs to its original batch; use that entry and execution')
    if original:
        database = conn.execute('PRAGMA database_list').fetchone()[2]
        return read_binding(original, workspace=Path(database).parent)
    return None


def _saved_raw_recovery(conn, command, config, amount):
    """Keep the existing local raw-receipt recovery lane inside its Topic."""
    if command.get('kind') != 'operation_reconciliation' or config.get('mode') != 'recovery' or amount != 0:
        return False
    evidence = command.get('evidence') or {}
    if evidence.get('kind') != 'saved_raw' or not has_table(conn, 'execution_raw_responses'):
        return False
    original = row(conn, 'SELECT e.config_json FROM execution_operations o JOIN execution_raw_responses r '
        'ON r.operation_id=o.operation_id JOIN execution_state e ON e.execution_id=o.execution_id '
        'WHERE o.operation_id=? AND o.request_hash=? AND r.raw_id=?',
        (command.get('operation_id'), command.get('expected_request_hash'), evidence.get('raw_id')))
    return bool(original and json.loads(original['config_json']).get('batch_binding') == topic_binding(conn))


def guard_submission(conn, command, config, key, amount):
    if config.get('mode') == 'local':
        if topic_binding(conn) and (command.get('kind') not in LOCAL_KINDS or amount != 0):
            raise RuntimeControlError('runtime_local_only', 'Batch local commands cannot launch Policy, providers or paid effects')
        return
    if topic_binding(conn) and _saved_raw_recovery(conn, command, config, amount):
        return
    bound = _local_binding(conn, config)
    if not bound:
        return
    budget = RuntimeService(conn).budget()
    if budget['initialized'] and budget['limit_microusd'] != bound['entry']['allocation_microusd']:
        raise RuntimeControlError('batch_allocation_conflict', 'The original static Topic ceiling changed')
    if config.get('research_route_continuation'):
        raise FrameworkError('route_continuation_retired', 'Legacy research_route_continuation is retired in v2')
    if (command.get('kind') != 'policy' or key != _start_key(bound['binding']) or
            amount != bound['entry']['allocation_microusd'] or config != _expected_config(bound)):
        raise RuntimeControlError('batch_execution_conflict', 'Batch startup must reuse its exact Policy command and static allocation')
    with _connect(bound['binding']['registry_path']) as registry:
        entry = row(registry, 'SELECT status,desired_control FROM batch_entries WHERE batch_id=? AND entry_id=?',
                    (bound['binding']['batch_id'], bound['binding']['entry_id']))
    if not entry or entry['status'] not in {'starting', 'running'} or entry['desired_control'] != 'run':
        raise RuntimeControlError('batch_queue_wait', 'This Topic must wait for its persistent batch slot')


def guard_execution(conn, execution):
    """Recheck the slot at the same R2 fence as every send/publication."""
    if topic_binding(conn) and _saved_raw_recovery(conn, execution['command'], execution['config'], execution['budget']['limit_microusd']):
        return
    bound = _local_binding(conn, execution['config'])
    if not bound:
        return
    if execution['config'].get('research_route_continuation'):
        raise FrameworkError('route_continuation_retired', 'Legacy research_route_continuation is retired in v2')
    elif execution['config'] != _expected_config(bound):
        raise RuntimeControlError('batch_execution_conflict', 'The execution differs from its original batch configuration')
    with _connect(bound['binding']['registry_path']) as registry:
        entry = row(registry, 'SELECT * FROM batch_entries WHERE batch_id=? AND entry_id=?',
                    (bound['binding']['batch_id'], bound['binding']['entry_id']))
        if bound['manifest'].get('max_admitted_topics') is not None:
            admission = row(registry, 'SELECT state FROM batch_admissions WHERE batch_id=? AND entry_id=?',
                            (bound['binding']['batch_id'], bound['binding']['entry_id']))
            if not admission or admission['state'] != 'admitted':
                raise RuntimeControlError('batch_queue_wait', 'This execution has no admitted Topic slot')
    if (not entry or entry['execution_id'] not in {None, execution['execution_id']} or
            entry['status'] not in {'starting', 'running'} or entry['desired_control'] != 'run'):
        raise RuntimeControlError('batch_queue_wait', 'This execution has no active batch slot')


class _LocalTreeWorkerManager:
    """In-process TreePipelineEngine worker runner when UI PolicyWorkerManager is absent."""

    def __init__(self, delegate=None):
        self._delegate = delegate
        self._threads: dict[str, threading.Thread] = {}

    def active(self, run_id: str | None) -> bool:
        if run_id and run_id in self._threads and self._threads[run_id].is_alive():
            return True
        if self._delegate is not None and hasattr(self._delegate, 'active'):
            return self._delegate.active(run_id)
        return False

    def start(self, workspace: Path, config: dict, *, idempotency_key: str) -> dict:
        if config.get('engine') != 'tree' and (config.get('research_tree') or {}).get('protocol') != 'tree-pipeline/v2':
            if self._delegate is not None:
                return self._delegate.start(workspace, config, idempotency_key=idempotency_key)
        from ..policy.runtime import build_tree_engine
        engine = build_tree_engine(workspace, config)
        try:
            exec_state = engine._ensure_execution(idempotency_key=idempotency_key)
            exec_id = exec_state['execution_id']
        finally:
            engine.close()

        def _run():
            worker_engine = build_tree_engine(workspace, config, execution_id=exec_id)
            try:
                worker_engine.run(idempotency_key=idempotency_key)
            finally:
                worker_engine.close()

        t = threading.Thread(target=_run, daemon=True, name=f'tree-worker-{exec_id[:12]}')
        self._threads[exec_id] = t
        t.start()
        return {'execution_id': exec_id, 'policy_run_id': exec_id}

    def resume_execution(self, workspace: Path, execution: dict, *, batch_dispatch: bool = False) -> dict:
        cfg = dict(execution.get('config') or {})
        if cfg.get('engine') != 'tree' and (cfg.get('research_tree') or {}).get('protocol') != 'tree-pipeline/v2':
            if self._delegate is not None:
                return self._delegate.resume_execution(workspace, execution, batch_dispatch=batch_dispatch)
        from ..policy.runtime import build_tree_engine
        exec_id = execution['execution_id']

        def _run():
            worker_engine = build_tree_engine(workspace, cfg, execution_id=exec_id)
            try:
                worker_engine.resume(exec_id)
            finally:
                worker_engine.close()

        t = threading.Thread(target=_run, daemon=True, name=f'tree-worker-{exec_id[:12]}')
        self._threads[exec_id] = t
        t.start()
        return execution


class BatchService:
    def __init__(self, registry_path, worker_manager=None, readonly_checker: Callable[[Path | str], bool] | None = None):
        self.path = _path(registry_path)
        if worker_manager is None:
            delegate = None
            try:
                from ..ui.policy_worker import PolicyWorkerManager
                delegate = PolicyWorkerManager()
            except ImportError:
                delegate = None
            worker_manager = _LocalTreeWorkerManager(delegate=delegate)
        self.workers = worker_manager
        self.readonly_checker = readonly_checker
        self._stop = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._thread = None
        self.last_error = None

    def _is_readonly(self, workspace: Path | str) -> bool:
        return bool(
            is_readonly_workspace(workspace)
            or (self.readonly_checker is not None and bool(self.readonly_checker(workspace)))
        )

    def _initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _connect(self.path, write=True) as conn:
            conn.executescript(SCHEMA)

    def _normalize(self, value):
        try:
            from ..ui.policy_worker import validate_research_preparation
        except ImportError:
            validate_research_preparation = None
        from ..policy.runtime import freeze_runtime_config
        PROTOCOL = 'tree-pipeline/v2'
        from .service import DEFAULT_RECOVERY
        if not isinstance(value, dict) or set(value) - {'batch_id', 'authorized_total_microusd', 'max_active_topics', 'max_admitted_topics', 'entries', 'accounts', 'resources'}:
            raise FrameworkError('batch_manifest_invalid', 'Unknown batch manifest fields')
        identity, amount, maximum = value.get('batch_id'), value.get('authorized_total_microusd'), value.get('max_active_topics', 2)
        if not isinstance(identity, str) or not 1 <= len(identity) <= 120 or type(maximum) is not int or maximum < 1:
            raise FrameworkError('batch_manifest_invalid', 'A batch identity and positive configurable Topic capacity are required')
        RuntimeService._amount(amount)
        if not isinstance(value.get('entries'), list) or not value['entries']:
            raise FrameworkError('batch_manifest_invalid', 'Choose explicit Topic entries')
        entries, identifiers, paths = [], set(), []
        for item in value['entries']:
            if not isinstance(item, dict) or set(item) != {'entry_id', 'workspace', 'allocation_microusd', 'config'}:
                raise FrameworkError('batch_manifest_invalid', 'Every entry needs a Topic, static allocation and execution configuration')
            entry_id, allocation = item['entry_id'], item['allocation_microusd']
            if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 120 or entry_id in identifiers:
                raise FrameworkError('batch_manifest_invalid', 'Entry identities must be distinct')
            RuntimeService._amount(allocation)
            workspace = _path(item['workspace'])
            if not (workspace / 'research.db').is_file() or any(workspace == other or workspace in other.parents or other in workspace.parents for other in paths):
                raise FrameworkError('batch_topic_invalid', 'Explicit Topic databases must exist in independent directories')
            config = dict(item['config'])
            if config.get('batch_binding') or config.get('budget_microusd', allocation) != allocation:
                raise FrameworkError('batch_allocation_conflict', 'The static allocation cannot differ from the Topic execution cap')
            if not config.get('research_tree'):
                raise FrameworkError('batch_preparation_required', 'Every batch entry must declare an authorized DFS completion target')
            is_v2_tree = isinstance(config.get('research_tree'), dict) and config['research_tree'].get('protocol') == 'tree-pipeline/v2'
            if not is_v2_tree and validate_research_preparation is not None:
                validate_research_preparation(config)
            with _connect(workspace / 'research.db', readonly_static=self._is_readonly(workspace)) as topic:
                if has_table(topic, 'policy_research_tree_config'):
                    saved_tree = row(topic, 'SELECT data_json FROM policy_research_tree_config WHERE singleton=1')
                    if saved_tree:
                        declared = json.loads(saved_tree['data_json'])
                        if (declared.get('protocol') != config['research_tree']['protocol']
                                or declared.get('completion_target') != config['research_tree'].get('completion_target')
                                or declared.get('authorization_scope') != config.get('authorization_scope')):
                            raise FrameworkError('batch_topic_goal_conflict', 'The Topic already freezes a different research scope or completion target')
            config = {k: v for k, v in config.items() if k not in {'max_steps', 'auto_continue'}}
            config = freeze_runtime_config({**config, 'policy_protocol': PROTOCOL, 'engine': 'tree', 'budget_microusd': allocation})
            config.setdefault('recovery_policy', DEFAULT_RECOVERY)
            entries.append({**item, 'workspace': str(workspace), 'config': config})
            identifiers.add(entry_id); paths.append(workspace)
        if sum(entry['allocation_microusd'] for entry in entries) > amount:
            raise FrameworkError('batch_allocation_exceeded', 'Topic ceilings exceed the explicit batch authorization')
        result = {'batch_id': identity, 'authorized_total_microusd': amount, 'max_active_topics': maximum,
                  'entries': entries, 'accounts': value.get('accounts', []), 'resources': value.get('resources', [])}
        if 'max_admitted_topics' in value:
            limit = value['max_admitted_topics']
            if type(limit) is not int or limit < 1:
                raise FrameworkError('batch_manifest_invalid', 'Topic admission capacity must be a positive integer')
            result['max_admitted_topics'] = limit
        from .shared_capacity import validate_manifest
        validate_manifest(result)
        return result

    def _binding(self, manifest, entry):
        return {'registry_path': str(self.path), 'batch_id': manifest['batch_id'], 'entry_id': entry['entry_id'],
                'manifest_sha256': digest(manifest)}

    def _verify_topic(self, manifest, entry):
        if self._is_readonly(entry['workspace']):
            raise FrameworkError('readonly_workspace', 'Workspace is read-only')
        with _connect(Path(entry['workspace']) / 'research.db', readonly_static=self._is_readonly(entry['workspace'])) as conn:
            binding = topic_binding(conn)
            if binding and binding != self._binding(manifest, entry):
                raise FrameworkError('batch_topic_reserved', 'A Topic cannot acquire another batch identity or shared registry')
            runtime = RuntimeService(conn)
            budget = runtime.budget()
            if (budget['initialized'] and budget['limit_microusd'] != entry['allocation_microusd'] or
                    not budget['initialized'] and (budget['settled_cost_microusd'] or budget['outstanding_hold_microusd'])):
                raise FrameworkError('batch_allocation_conflict', 'Existing Topic liabilities and ceiling must retain their original authorization')
            if not binding and (budget['unknown_hold_microusd'] or has_table(conn, 'execution_attempts') and row(conn,
                    "SELECT 1 FROM execution_attempts WHERE transport_status IN ('dispatching','outcome_unknown') OR billing_status='billing_unknown' LIMIT 1")):
                raise FrameworkError('batch_topic_unknown', 'Resolve original operation responsibility before enrolling a Topic')
            if not binding and any(execution['status'] not in TERMINAL for execution in runtime.executions()):
                raise FrameworkError('batch_topic_busy', 'An existing queued, paused or waiting execution must stay outside a new batch')
            from ..research.service import ResearchService
            if entry['config'].get('mode') == 'fake' and ResearchService(conn)._workspace_live():
                raise FrameworkError('live_workspace_requires_live_mode', 'A research workspace cannot use an offline fixture profile')

    def create(self, manifest, *, idempotency_key):
        manifest = self._normalize(manifest)
        if not idempotency_key:
            raise FrameworkError('idempotency_required', 'Batch creation needs a stable command key')
        for entry in manifest['entries']:
            self._verify_topic(manifest, entry)
        self._initialize()
        request = canonical({'create': manifest})
        with _connect(self.path) as conn:
            self._create_conflicts(conn, manifest, idempotency_key, request)
        from .shared_capacity import register_manifest
        register_manifest(self.path, manifest)
        with _connect(self.path, write=True) as conn, transaction(conn):
            self._create_conflicts(conn, manifest, idempotency_key, request)
            conn.execute('INSERT OR IGNORE INTO batch_commands VALUES(?,?,NULL)', (idempotency_key, request))
            conn.execute("INSERT OR IGNORE INTO batch_manifests VALUES(?,?,?,'binding',?)",
                         (manifest['batch_id'], digest(manifest), canonical(manifest), now()))
            for ordinal, entry in enumerate(manifest['entries']):
                conn.execute("INSERT OR IGNORE INTO batch_entries VALUES(?,?,?,?,NULL,NULL,'binding','run',0,NULL)",
                             (manifest['batch_id'], entry['entry_id'], entry['workspace'], ordinal))
        for entry in manifest['entries']:
            with _connect(Path(entry['workspace']) / 'research.db', write=True) as conn, transaction(conn):
                if not has_table(conn, 'execution_commands'):
                    from .store import initialize as init_execution_store
                    init_execution_store(conn)
                value = self._binding(manifest, entry)
                if topic_binding(conn) not in (None, value):
                    raise FrameworkError('batch_topic_reserved', 'The Topic was enrolled by another coordinator')
                conn.execute(
                    'INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) '
                    'VALUES(?,?,?,?,?,?)',
                    ('batch-topic-binding:singleton', digest(value), 'batch_topic_binding', '@batch', canonical(value), now()),
                )
        with _connect(self.path, write=True) as conn, transaction(conn):
            conn.execute("UPDATE batch_entries SET status='queued' WHERE batch_id=? AND status='binding'", (manifest['batch_id'],))
            conn.execute("UPDATE batch_manifests SET status='ready' WHERE batch_id=?", (manifest['batch_id'],))
            conn.execute('UPDATE batch_commands SET result_json=? WHERE command_key=?', (canonical({'batch_id': manifest['batch_id']}), idempotency_key))
        return self.snapshot(manifest['batch_id'])

    @staticmethod
    def _create_conflicts(conn, manifest, key, request):
        prior = row(conn, 'SELECT * FROM batch_commands WHERE command_key=?', (key,))
        if prior and prior['request_json'] != request:
            raise FrameworkError('idempotency_conflict', 'The original batch command differs')
        old = row(conn, 'SELECT * FROM batch_manifests WHERE batch_id=?', (manifest['batch_id'],))
        if old and old['manifest_json'] != canonical(manifest):
            raise FrameworkError('batch_manifest_conflict', 'An existing batch manifest is immutable')
        for entry in manifest['entries']:
            old_entry = row(conn, 'SELECT batch_id,entry_id FROM batch_entries WHERE workspace=?', (entry['workspace'],))
            if old_entry and old_entry != {'batch_id': manifest['batch_id'], 'entry_id': entry['entry_id']}:
                raise FrameworkError('batch_topic_reserved', 'A Topic cannot be enrolled in two batch entries')

    def _manifest(self, conn, batch_id):
        value = row(conn, 'SELECT * FROM batch_manifests WHERE batch_id=?', (batch_id,))
        if not value:
            raise FrameworkError('batch_missing', batch_id)
        return json.loads(value['manifest_json'])

    def _topic(self, manifest, entry):
        specification = next(item for item in manifest['entries'] if item['entry_id'] == entry['entry_id'])
        from ..policy.tree_store import TERMINAL_TARGETS
        target = specification['config']['research_tree']['completion_target']
        result = {**entry, 'allocation_microusd': specification['allocation_microusd'], 'current_branch_id': None,
                  'stage': None, 'wait_reason': entry.get('error'), 'deliverables': [], 'runtime_status': None,
                  'completion_target': target, 'authorization_scope': specification['config'].get('authorization_scope') or 'full_research',
                  'configuration_sha256': digest(specification['config']), 'final_version_id': None,
                  'scientific_qualification': None, 'final_conclusion_id': None, 'completion_execution_id': None,
                  'completion_origin': None, 'goal_verified': False, 'delivery_verified':False, 'plan_reviewed_verified':False, 'timing': None}
        # One coherent projection, no cache survives this connection or tick.
        with _connect(Path(entry['workspace']) / 'research.db', readonly_static=self._is_readonly(entry['workspace'])) as conn, read_scope(conn):
            runtime = RuntimeService(conn)
            from ..research.service import ResearchService
            research = ResearchService(conn)
            contract = research.current_contract()
            result['title'] = (contract or {}).get('payload', {}).get('topic') or Path(entry['workspace']).name
            result['budget'] = runtime.budget()
            identity = entry['execution_id']
            if not identity and has_table(conn, 'execution_commands'):
                saved = row(conn, 'SELECT execution_id FROM execution_commands WHERE idempotency_key=?', (_start_key(self._binding(manifest, specification)),))
                identity = saved['execution_id'] if saved else None
            execution = runtime.get_execution(identity) if identity else None
            result['_execution'] = execution
            from ..experiments.responsibility import requests
            result['pending_user_requests'] = [q for q in requests(conn, identity) if not q['answered']]
            if execution:
                from ..providers.resilience import dispatch_blockers
                uncertain = execution['budget']['unknown_hold_microusd'] or any(
                    r.get('code') == 'outcome_unknown' for r in execution['blocking_reasons'])
                result['transport_dispatch_blockers'] = dispatch_blockers(conn, identity) if uncertain else []
                from .shared_capacity import wait_projection, account_blocks
                result['shared_waits'] = wait_projection(self.path, identity)
                result['account_blocks'] = account_blocks(conn, identity)
                result['source_retry_waits'] = []
                result['waiting_details'] = (execution.get('result') or {}).get('diagnostics', {})
                if result['source_retry_waits']:
                    result['waiting_details'] = {**result['waiting_details'], 'wait_type':'source_retry',
                        'sources':result['source_retry_waits']}
                if result['pending_user_requests']:
                    result['waiting_details'] = {**result['waiting_details'], 'wait_type':'user_decision'}
                execution_result = execution.get('result') or {}
                result['error'] = execution.get('error') or execution_result.get('error') or entry.get('error')
                result['error_code'] = execution_result.get('error_code')
                result.update(execution_id=identity, policy_run_id=execution['command'].get('policy_run_id'),
                    runtime_status=execution['status'], wait_reason=execution.get('error') or (execution.get('result') or {}).get('status'))
                result['timing'] = {key: execution.get(key) for key in ('created_at', 'started_at', 'finished_at')}
                status = execution['status']
                if status == 'completed':
                    status = (execution.get('result') or {}).get('status', 'completed')
                elif status == 'queued':
                    status = 'starting' if entry['status'] in {'starting', 'running'} else 'queued'
                if (status == 'running' and not (execution.get('worker') or {}).get('lease_valid') and
                        (execution['budget']['unknown_hold_microusd'] or any(reason.get('code') == 'outcome_unknown' for reason in execution['blocking_reasons']))):
                    status = 'waiting'
                    result['wait_reason'] = 'outcome_unknown'
                result['status'] = status
                if execution['desired_control'] != 'run':
                    result['desired_control'] = execution['desired_control']
            from ..policy import research_rounds
            round_id = (execution['config'] if execution else specification['config']).get('round_id')
            # A batch reports its owned execution's scientific scope, even if a
            # later manual round has since become active in the same Topic.
            with research_rounds.historical_scope(conn,round_id):
                from ..policy.tree_store import tree_enabled, current_cursor
                if round_id is None:
                    # Legacy cursor-only history remains readable. Qualification
                    # and explicit pause/stop still come from R1/R2 below.
                    saved_cursor = row(conn, 'SELECT data_json FROM policy_research_tree_cursor WHERE singleton=1') if has_table(conn, 'policy_research_tree_cursor') else None
                    tree = json.loads(saved_cursor['data_json']) if saved_cursor else None
                else:
                    tree = current_cursor(conn) if tree_enabled(conn) else None
                is_v2_tree = bool(
                    execution
                    and (
                        (execution.get('config') or {}).get('protocol') == 'tree-pipeline/v2'
                        or (execution.get('config') or {}).get('policy_protocol') == 'tree-pipeline/v2'
                        or ((execution.get('config') or {}).get('research_tree') or {}).get('protocol') == 'tree-pipeline/v2'
                        or (execution.get('result') or {}).get('protocol') == 'tree-pipeline/v2'
                    )
                )
                if (is_v2_tree and execution.get('active_branch_id')
                        and has_table(conn, 'research_tree_checkpoints')):
                    from ..policy import tree_store
                    from ..policy.tree_engine import STAGE_TO_KIND
                    result['current_branch_id'] = execution['active_branch_id']
                    ckpt = tree_store.latest_checkpoint(conn, execution['active_branch_id'], execution_id=identity)
                    if ckpt:
                        result['stage'] = STAGE_TO_KIND.get(ckpt['stage'], ckpt['stage'])
                        if ckpt.get('version_id') and ckpt.get('stage_status') == 'completed':
                            result['final_version_id'] = result['final_version_id'] or ckpt['version_id']
                elif tree is not None:
                    result['current_branch_id'] = tree.get('active_branch_id')
                    if tree.get('active_branch_id') and has_table(conn, 'policy_research_tree_versions'):
                        version = row(conn, 'SELECT v.kind,v.version_id FROM policy_research_tree_versions t JOIN research_versions v ON v.version_id=t.version_id '
                            'WHERE t.branch_id=? ORDER BY t.rowid DESC LIMIT 1', (tree['active_branch_id'],))
                        result['stage'] = version['kind'] if version else None
                    if tree.get('status') in TERMINAL_TARGETS:
                        result['reported_completion'] = tree['status']
                        result['final_version_id'] = tree.get('final_version_id')
                        if tree['status'] == target:
                            if execution is None or execution['status'] == 'completed':
                                result['status'] = target
                            result['deliverables'].append({'kind': 'reviewed_plan' if target == 'plan_reviewed' else 'complete_plan' if target == 'plan_delivered' else 'prepared_plan',
                                                           'version_id': tree.get('final_version_id')})
                        else:
                            result.update(status='failed', wait_reason='batch_completion_target_mismatch')
                reported = (execution.get('result') or {}) if execution else {}
                if reported.get('status') in TERMINAL_TARGETS:
                    result['reported_completion'] = reported['status']
                    if reported['status'] == target and result.get('wait_reason') != 'batch_completion_target_mismatch':
                        result['deliverables'].append(reported)
                        result['final_version_id'] = (
                            result['final_version_id']
                            or reported.get('version_id')
                            or reported.get('plan_version_id')
                            or reported.get('final_version_id')
                        )
                    else:
                        result.update(status='failed', wait_reason='batch_completion_target_mismatch')
                if result['final_version_id'] and has_table(conn, 'research_versions'):
                    version = research.get_version(result['final_version_id'])
                    if version:
                        qualification = research.eligibility(version['version_id'])
                        result['scientific_qualification'] = {'version_id': version['version_id'], **{
                            key: qualification.get(key) for key in ('qualification', 'review_policy_version', 'review_completed', 'review_bundle_id',
                                'required_reviewers', 'completed_reviewers', 'blocking_reasons')}}
                        saved = None
                        if has_table(conn, 'policy_science_conclusions'):
                            saved = row(conn, "SELECT data_json FROM policy_science_conclusions WHERE json_extract(data_json,'$.status')=? "
                                "AND json_extract(data_json,'$.version_id')=? AND json_extract(data_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1", (target, version['version_id'], round_id))
                        if saved:
                            conclusion = json.loads(saved['data_json'])
                            result['final_conclusion_id'] = conclusion.get('conclusion_id')
                            origin = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (conclusion.get('job_id'),))
                            result['completion_execution_id'] = origin.get('execution_id') if origin else None
                            result['completion_origin'] = ('this_execution' if identity and result['completion_execution_id'] == identity
                                                           else 'prior_topic_record')
                            from ..policy.delivery import _plan_completeness
                            owned_delivery = bool(identity and result['completion_execution_id'] == identity
                                and execution['status'] == 'completed' and execution['desired_control'] == 'run')
                            result['delivery_details'] = (_plan_completeness(conn, version['version_id']) if owned_delivery else
                                {'complete': False, 'reason': 'not_delivered_by_this_execution'})
                            result['delivery_verified'] = result['delivery_details']['complete']
                            applicable = self._legacy_conclusion_applicable(conn, research, conclusion) is True
                            result['delivery_verified'] = result['delivery_verified'] and applicable
                            result['plan_reviewed_verified'] = (owned_delivery and applicable and qualification.get('qualification') == 'eligible'
                                and result['delivery_details'].get('innovation_supported') is not False
                                and qualification.get('review_completed') is True
                                and qualification.get('required_reviewers') == qualification.get('completed_reviewers') == 1)
                            result['goal_verified'] = (owned_delivery and result['status'] == target and version['kind'] == 'experiment_plan'
                                and (result['delivery_verified'] if target == 'plan_delivered' else
                                     qualification.get('qualification') == 'eligible' and qualification.get('review_completed') is True
                                     and (target != 'plan_reviewed' or result['plan_reviewed_verified']))
                                and applicable)
                        elif is_v2_tree and execution and execution['status'] == 'completed' and execution['desired_control'] == 'run':
                            result['completion_execution_id'] = identity
                            result['completion_origin'] = 'this_execution'
                            reviewed_ok = bool(
                                qualification.get('qualification') == 'eligible'
                                and qualification.get('review_completed') is True
                            )
                            result['plan_reviewed_verified'] = reviewed_ok and (target == 'plan_reviewed')
                            result['goal_verified'] = reviewed_ok and (result['status'] == target) and (version['kind'] == 'experiment_plan')
            if result['status'] == target:
                result['wait_reason'] = execution.get('error') if execution else None
        if not execution and entry['desired_control'] in {'pause', 'stop'}:
            result['status'] = 'paused' if entry['desired_control'] == 'pause' else 'stopped'
        if result['status'] != target:
            result['goal_verified'] = False
        return result

    @staticmethod
    def _legacy_conclusion_applicable(conn, research, report):
        status = report.get('status')
        if status == 'plan_delivered':
            from ..policy.delivery import _plan_completeness
            value = _plan_completeness(conn, report.get('version_id'))
            return value['complete'] and value.get('chain') == report.get('delivery', {}).get('chain')
        if status == 'preparation_ready':
            from ..experiments.service import ExperimentService
            from ..experiments.preparation import readiness
            from ..experiments import store as experiment_store
            prepared = experiment_store.get(conn, report.get('preparation_id'))
            if not prepared:
                return False
            try:
                value = readiness(ExperimentService(conn), report['version_id'], prepared['implementation_id'], job_id=prepared['job_id'])
                return value['binding_fingerprint'] == prepared['binding_fingerprint']
            except FrameworkError:
                return False
        if status == 'plan_reviewed':
            from ..research.design_oversight import is_exploratory, protocol
            qualification = research.eligibility(report.get('version_id'))
            return (qualification['qualification'] == 'eligible'
                    and (not is_exploratory(protocol(conn))
                         or qualification.get('novelty_status') == 'contrast_supported'))
        if status == 'design_ready':
            return research.eligibility(report.get('version_id'))['qualification'] == 'eligible'
        if status == 'proposal_reviewed':
            version = research.get_version(report.get('version_id'))
            if not version or research._version_issues(version):
                return False
            current = research.eligibility(version['version_id'])
            return bool(current.get('review_completed') and current.get('completed_reviewers') == 3
                        and current.get('review_bundle_id') == report.get('review_bundle_id'))
        return None

    def entry_workspace(self, batch_id: str, entry_id: str) -> str | None:
        if not self.path.is_file():
            return None
        with _connect(self.path) as conn:
            if not has_table(conn, 'batch_entries'):
                return None
            saved = row(conn, 'SELECT workspace FROM batch_entries WHERE batch_id=? AND entry_id=?', (batch_id, entry_id))
            return saved['workspace'] if saved else None

    def snapshot(self, batch_id):
        if not self.path.is_file():
            raise FrameworkError('batch_missing', batch_id)
        with _connect(self.path) as conn:
            manifest = self._manifest(conn, batch_id)
            entries = [self._topic(manifest, item) for item in rows(conn, 'SELECT * FROM batch_entries WHERE batch_id=? ORDER BY ordinal', (batch_id,))]
            admitted = {r['entry_id'] for r in rows(conn, "SELECT entry_id FROM batch_admissions WHERE batch_id=? AND state='admitted'", (batch_id,))} if has_table(conn, 'batch_admissions') else set()
        self._account_waits(manifest, entries)
        for entry in entries:
            entry['admitted'] = entry['entry_id'] in admitted
            entry['worker_active'] = bool(self.workers.active(entry.get('policy_run_id')))
            entry.pop('_execution', None)
        from ..policy.tree_store import TERMINAL_TARGETS
        terminal = {*TERMINAL_TARGETS, 'completed', 'inconclusive', 'failed', 'stopped'}
        status = ('completed' if all(e['status'] in terminal for e in entries) else
                  'running' if any(e['status'] in {'starting', 'running', 'draining'} for e in entries) else
                  'queued' if any(e['status'] == 'queued' for e in entries) else 'waiting')
        return {key: manifest[key] for key in ('batch_id', 'authorized_total_microusd', 'max_active_topics')} | {
            'status': status, 'manifest_sha256': digest(manifest), 'max_admitted_topics': manifest.get('max_admitted_topics'),
            'completion_targets': sorted({entry['completion_target'] for entry in entries}), 'entries': entries}

    @staticmethod
    def _account_waits(manifest, entries):
        from .shared_capacity import affected_account_blocks
        blocked = [b for e in entries for b in e.get('account_blocks', [])]
        for entry in entries:
            config = next(s['config'] for s in manifest['entries'] if s['entry_id'] == entry['entry_id'])
            entry['shared_account_blocks'] = affected_account_blocks(config, blocked) if blocked else []
            if entry['shared_account_blocks']:
                entry['waiting_details'] = {**entry.get('waiting_details', {}), 'wait_type':'account_blocked',
                                            'accounts':entry['shared_account_blocks']}

    def list(self):
        if not self.path.is_file():
            return []
        with _connect(self.path) as conn:
            identities = [item[0] for item in conn.execute('SELECT batch_id FROM batch_manifests ORDER BY rowid')]
        return [self.snapshot(identity) for identity in identities]

    def tick(self, batch_id=None):
        if not self.path.is_file():
            return []
        with _scheduler_lock(self.path) as acquired:
            if not acquired:
                return self.snapshot(batch_id) if batch_id else self.list()
            with _connect(self.path) as conn:
                manifests = [json.loads(item['manifest_json']) for item in rows(conn, "SELECT manifest_json FROM batch_manifests WHERE status='ready'" +
                    (' AND batch_id=?' if batch_id else '') + ' ORDER BY rowid', (batch_id,) if batch_id else ())]
            for manifest in manifests:
                with _connect(self.path) as conn:
                    saved = rows(conn, 'SELECT * FROM batch_entries WHERE batch_id=? ORDER BY ordinal', (manifest['batch_id'],))
                projected = [self._topic(manifest, entry) for entry in saved]
                self._account_waits(manifest, projected)
                from .shared_capacity import resume_ready
                from ..experiments.responsibility import resume_answered
                for entry in projected:
                    if self._is_readonly(entry['workspace']):
                        if entry['status'] not in TERMINAL:
                            entry['status'] = 'waiting'
                            entry['_readonly_waiting'] = True
                        continue
                    execution = entry['_execution']
                    if entry.get('shared_account_blocks'):
                        if entry['desired_control'] == 'run' and entry['status'] not in TERMINAL:
                            self.control(manifest['batch_id'], entry['entry_id'], 'pause',
                                idempotency_key='account-block:'+entry['entry_id']+':'+digest(entry['shared_account_blocks']),
                                reason='Provider receipt requires account attention; preserve this execution and all liabilities')
                            entry.update(self._topic(manifest, {**entry, 'desired_control':'pause'}))
                        continue
                    if entry['desired_control'] == 'run' and execution:
                        with _connect(Path(entry['workspace']) / 'research.db', write=True) as topic:
                            answered = resume_answered(topic, execution)
                        if answered:
                            entry.update(self._topic(manifest, {**entry, 'status':'queued'}))
                            execution = entry['_execution']
                    if (entry['desired_control'] == 'run' and execution and execution['status'] == 'waiting'
                            and not entry.get('pending_user_requests') and not entry.get('transport_dispatch_blockers')
                            and not execution['budget']['blocked'] and any(w['status']=='retry_ready' for w in entry.get('source_retry_waits', []))):
                        due = []
                    if (entry['desired_control'] == 'run' and execution and execution['status'] == 'waiting'
                            and not entry.get('transport_dispatch_blockers') and not execution['budget']['blocked']
                            and resume_ready(execution['config']['batch_binding'], execution['execution_id'], workspace=entry['workspace'])):
                        with _connect(Path(entry['workspace']) / 'research.db', write=True) as topic:
                            RuntimeService(topic).control(execution['execution_id'], 'resume',
                                expected_control_revision=execution['control_revision'],
                                idempotency_key='batch-capacity-resume:' + execution['execution_id'] + ':' + str(execution['control_revision']),
                                reason='Original shared capacity ticket is eligible again')
                        entry.update(self._topic(manifest, {**entry, 'status': 'queued'}))
                with _connect(self.path, write=True) as conn, transaction(conn):
                    for entry in projected:
                        if entry.get('_readonly_waiting'):
                            conn.execute("UPDATE batch_entries SET execution_id=?,policy_run_id=?,status='waiting',error='Workspace is read-only' WHERE batch_id=? AND entry_id=?",
                                (entry['execution_id'], entry['policy_run_id'], entry['batch_id'], entry['entry_id']))
                        else:
                            conn.execute('UPDATE batch_entries SET execution_id=?,policy_run_id=?,status=? WHERE batch_id=? AND entry_id=?',
                                (entry['execution_id'], entry['policy_run_id'], entry['status'], entry['batch_id'], entry['entry_id']))
                    held = sum(entry['status'] in {'starting', 'running', 'draining'} for entry in projected)
                    admission_limit = manifest.get('max_admitted_topics')
                    admitted = set()
                    if admission_limit is not None:
                        admitted = {r['entry_id'] for r in rows(conn,
                            "SELECT entry_id FROM batch_admissions WHERE batch_id=? AND state='admitted'", (manifest['batch_id'],))}
                        for entry in projected:
                            execution = entry['_execution']
                            quiescent = (not self.workers.active(entry['policy_run_id']) and
                                not (execution or {}).get('inflight') and
                                not ((execution or {}).get('worker') or {}).get('lease_valid'))
                            release = (execution or {}).get('status') in TERMINAL or entry['status'] in TERMINAL or entry.get('pending_user_requests') or entry['desired_control'] in {'pause','stop'}
                            if entry['entry_id'] in admitted and release and quiescent:
                                conn.execute("UPDATE batch_admissions SET state='released' WHERE batch_id=? AND entry_id=?",
                                    (entry['batch_id'], entry['entry_id']))
                                admitted.remove(entry['entry_id'])
                                conn.execute('INSERT INTO batch_events(batch_id,entry_id,kind,payload_json,created_at) VALUES(?,?,?,?,?)',
                                    (entry['batch_id'],entry['entry_id'],'admission_released',canonical({'status':entry['status']}),now()))
                    launches = []
                    for entry in projected:
                        if self._is_readonly(entry['workspace']):
                            continue
                        current = row(conn, 'SELECT * FROM batch_entries WHERE batch_id=? AND entry_id=?', (entry['batch_id'], entry['entry_id']))
                        execution = entry['_execution']
                        if current['desired_control'] != 'run' or entry['status'] not in {'queued', 'starting', 'running'}:
                            continue
                        if execution and (execution['desired_control'] != 'run' or entry.get('transport_dispatch_blockers') or
                                          execution['budget']['blocked']):
                            continue
                        if self.workers.active(entry['policy_run_id']) or execution and (execution.get('worker') or {}).get('lease_valid'):
                            continue
                        if entry['status'] == 'queued':
                            if held >= manifest['max_active_topics']:
                                continue
                            if admission_limit is not None and entry['entry_id'] not in admitted:
                                if len(admitted) >= admission_limit:
                                    continue
                                conn.execute("INSERT INTO batch_admissions VALUES(?,?,'admitted') ON CONFLICT(batch_id,entry_id) DO UPDATE SET state='admitted'",
                                    (entry['batch_id'],entry['entry_id']))
                                admitted.add(entry['entry_id'])
                                conn.execute('INSERT INTO batch_events(batch_id,entry_id,kind,payload_json,created_at) VALUES(?,?,?,?,?)',
                                    (entry['batch_id'],entry['entry_id'],'topic_admitted','{}',now()))
                            held += 1
                        conn.execute("UPDATE batch_entries SET status='starting',error=NULL WHERE batch_id=? AND entry_id=?", (entry['batch_id'], entry['entry_id']))
                        conn.execute('INSERT INTO batch_events(batch_id,entry_id,kind,payload_json,created_at) VALUES(?,?,?,?,?)',
                            (entry['batch_id'], entry['entry_id'], 'launch_intent', canonical({'execution_id': entry['execution_id']}), now()))
                        launches.append(entry)
                for entry in launches:
                    specification = next(item for item in manifest['entries'] if item['entry_id'] == entry['entry_id'])
                    binding = self._binding(manifest, specification)
                    try:
                        if entry['_execution']:
                            self.workers.resume_execution(Path(entry['workspace']), entry['_execution'], batch_dispatch=True)
                            result = entry['_execution']
                        else:
                            result = self.workers.start(Path(entry['workspace']), {**specification['config'], 'batch_binding': binding},
                                idempotency_key=_start_key(binding))
                        with _connect(self.path, write=True) as conn, transaction(conn):
                            conn.execute("UPDATE batch_entries SET execution_id=?,policy_run_id=?,status='running' WHERE batch_id=? AND entry_id=?",
                                (result['execution_id'], result.get('policy_run_id') or result.get('command', {}).get('policy_run_id'), entry['batch_id'], entry['entry_id']))
                    except Exception as error:
                        # A submitted command may have lost its local receipt; the
                        # next tick finds that exact command before attempting start.
                        recovered = self._topic(manifest, entry)
                        with _connect(self.path, write=True) as conn, transaction(conn):
                            conn.execute('UPDATE batch_entries SET status=?,error=? WHERE batch_id=? AND entry_id=?',
                                ('starting' if recovered['_execution'] else 'waiting', str(error), entry['batch_id'], entry['entry_id']))
                        self.last_error = str(error)
        return self.snapshot(batch_id) if batch_id else self.list()

    def control(self, batch_id, entry_id, action, *, idempotency_key, reason='', expected_control_revision=None):
        if action not in {'pause', 'resume', 'stop'} or not idempotency_key:
            raise FrameworkError('invalid_control', 'Use an explicit idempotent batch control')
        request = canonical({'batch_id': batch_id, 'entry_id': entry_id, 'action': action, 'reason': reason,
                             'expected_control_revision': expected_control_revision})
        with _connect(self.path, write=True) as conn, transaction(conn):
            manifest = self._manifest(conn, batch_id)
            previous = row(conn, 'SELECT * FROM batch_commands WHERE command_key=?', (idempotency_key,))
            if previous:
                if previous['request_json'] != request:
                    raise FrameworkError('idempotency_conflict', 'The original batch control differs')
                saved_result = json.loads(previous['result_json'] or '{}')
                if saved_result and not saved_result.get('pending'):
                    return saved_result
            entry = row(conn, 'SELECT * FROM batch_entries WHERE batch_id=? AND entry_id=?', (batch_id, entry_id))
            if not entry:
                raise FrameworkError('batch_entry_missing', entry_id)
            if self._is_readonly(entry['workspace']):
                raise FrameworkError('readonly_workspace', 'Workspace is read-only')
            projected = self._topic(manifest, entry)
            execution = projected['_execution']
            from ..policy.tree_store import TERMINAL_TARGETS
            if not previous and action == 'resume' and projected['status'] in {*TERMINAL_TARGETS, 'completed', 'inconclusive', 'stopped', 'failed'}:
                raise FrameworkError('execution_terminal', 'A terminal batch entry cannot restart')
            if not previous and expected_control_revision is not None and expected_control_revision != entry['control_revision']:
                raise FrameworkError('conflict', 'Batch entry control changed')
            if not previous:
                saved_result = {'pending': True, 'execution_control_revision': execution['control_revision'] if execution else None}
                conn.execute('INSERT INTO batch_commands VALUES(?,?,?)', (idempotency_key, request, canonical(saved_result)))
                conn.execute('UPDATE batch_entries SET desired_control=?,control_revision=control_revision+1,status=? WHERE batch_id=? AND entry_id=?',
                    ('run' if action == 'resume' else action, 'queued' if action == 'resume' else projected['status'], batch_id, entry_id))
        if execution and execution['status'] not in TERMINAL:
            with _connect(Path(entry['workspace']) / 'research.db', write=True) as conn:
                runtime = RuntimeService(conn)
                runtime.control(execution['execution_id'], action, expected_control_revision=saved_result['execution_control_revision'],
                                idempotency_key='batch-control:' + idempotency_key, reason=reason)
        result = self.snapshot(batch_id)
        with _connect(self.path, write=True) as conn, transaction(conn):
            conn.execute('UPDATE batch_commands SET result_json=? WHERE command_key=?', (canonical(result), idempotency_key))
        return result

    def adopt_continuation(self, batch_id, entry_id, successor_id, *, idempotency_key):
        """Legacy route continuation is retired in tree-pipeline/v2."""
        raise FrameworkError('route_continuation_retired', 'Legacy route continuation is retired in v2')

    def enqueue_runtime_resume(self, execution):
        binding = execution['config']['batch_binding']
        bound = read_binding(binding)
        with _connect(self.path, write=True) as conn, transaction(conn):
            current = row(conn, 'SELECT * FROM batch_entries WHERE batch_id=? AND entry_id=?', (binding['batch_id'], binding['entry_id']))
            if current['execution_id'] != execution['execution_id'] or execution['desired_control'] != 'run' or execution['status'] in TERMINAL:
                raise RuntimeControlError('batch_execution_conflict', 'Resume the original nonterminal batch execution')
            conn.execute("UPDATE batch_entries SET desired_control='run',status='queued' WHERE batch_id=? AND entry_id=?",
                         (binding['batch_id'], binding['entry_id']))
        return self.tick(bound['manifest']['batch_id'])

    def start(self):
        def coordinate():
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception as error:
                    self.last_error = str(error)
                self._stop.wait(1)
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=coordinate, name='topic-batch-coordinator', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
