"""Cross-Topic FIFO capacity; original R2 records remain the only liability authority.

Adapt the retired account_queue's account mapping and FIFO, without its ambient
binding, global concurrency constant or release-on-owner-death behavior.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import weakref

from ..domain.contracts import FrameworkError
from ..storage.readonly import open_readonly_sqlite, readonly_connection
from .context import current_context, database_path, require_job
from .service import RuntimeControlError, RuntimeService
from .store import canonical, digest


def endpoint_identity(value):
    parts = urlsplit(value.rstrip('/'))
    if not parts.scheme or not parts.hostname:
        raise FrameworkError('shared_capacity_invalid', 'Accounts need an absolute provider endpoint')
    port = parts.port
    authority = parts.hostname.lower() + (':' + str(port) if port and (parts.scheme.lower(), port) not in {('https', 443), ('http', 80)} else '')
    return urlunsplit((parts.scheme.lower(), authority, parts.path.rstrip('/'), '', ''))


def engine_identity(config):
    endpoint = config.get('endpoint', '')
    if endpoint.startswith('ssh://'):
        parsed = urlsplit(endpoint)
        return 'ssh://' + str(parsed.hostname).lower() + ':' + str(parsed.port or 22)
    if endpoint.startswith(('unix:///', 'npipe:')):
        return endpoint.lower() if endpoint.startswith('npipe:') else endpoint
    raise FrameworkError('shared_resource_unbound', 'Shared compute needs its explicit engine endpoint')


def defaults_for_configs(configs, *, default_account_capacity: int = 6):
    """Pure preview of conservative capacities from explicit execution profiles.

    A profile reference is not a profile body: callers must resolve references
    through their existing profile API. This function performs no discovery,
    credential read, registry access or modification of a saved manifest.
    """
    if type(default_account_capacity) is not int or default_account_capacity < 1:
        raise FrameworkError('shared_capacity_invalid', 'Default account capacity must be a positive integer')
    import re
    groups, resources, unresolved = [], {}, []

    def diagnose(path, code, message):
        unresolved.append({'path': path, 'code': code, 'message': message})

    def model(value, path):
        if not isinstance(value, dict):
            diagnose(path, 'model_profile_unresolved', 'Resolve the explicit model profile reference before deriving shared capacity.')
            return
        required = ('account_id', 'base_url', 'credential_env')
        if not all(isinstance(value.get(key), str) and value[key].strip() for key in required):
            diagnose(path, 'model_identity_missing', 'Model capacity requires explicit account_id, base_url and credential_env.')
            return
        try:
            address = urlsplit(value['base_url'])
            if (address.scheme.lower() not in {'http', 'https'} or address.username is not None
                    or address.password is not None or address.query or address.fragment):
                raise ValueError('Not an explicit provider endpoint')
            endpoint = endpoint_identity(value['base_url'])
        except (FrameworkError, ValueError):
            diagnose(path + '.base_url', 'model_endpoint_invalid', 'Use an explicit HTTP provider endpoint without embedded credentials, query or fragment.')
            return
        credential = value['credential_env']
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', credential):
            diagnose(path + '.credential_env', 'credential_reference_invalid', 'Use an explicit environment variable name, not a credential value.')
            return
        aliases = value.get('aliases', [])
        if not isinstance(aliases, (list, tuple)) or any(not isinstance(alias, str) or not alias.strip() for alias in aliases):
            diagnose(path + '.aliases', 'account_aliases_invalid', 'Account aliases must be explicit nonempty identity strings.')
            return
        names = {value['account_id'].strip(), *(alias.strip() for alias in aliases)}
        routes = {(endpoint, credential)}
        matched = [group for group in groups if group['names'] & names or group['routes'] & routes]
        for group in matched:
            names |= group['names']; routes |= group['routes']; groups.remove(group)
        groups.append({'names': names, 'routes': routes})

    def profiles(value, path):
        if isinstance(value, dict):
            # These markers identify a profile body even if its account fields
            # are missing; a role/name mapping has none of these markers.
            if set(value) & {'account_id', 'base_url', 'credential_env', 'profile_id'} or isinstance(value.get('model'), str):
                model(value, path)
            elif value:
                for key, item in value.items():
                    profiles(item, path + '.' + str(key))
            else:
                diagnose(path, 'model_profile_unresolved', 'The model profile collection is empty.')
        elif isinstance(value, (list, tuple)):
            if not value:
                diagnose(path, 'model_profile_unresolved', 'The model profile collection is empty.')
            for index, item in enumerate(value):
                profiles(item, f'{path}[{index}]')
        else:
            model(value, path)

    def resource(kind, identity):
        resources[(kind, identity)] = {'resource_id': kind + '-' + digest(identity)[:20],
                                      'kind': kind, 'identity': identity, 'capacity': 1}

    if isinstance(configs, dict):
        configs = [configs]
    if not isinstance(configs, (list, tuple)):
        return {'accounts': [], 'resources': [], 'unresolved': [
            {'path': 'configs', 'code': 'execution_config_invalid', 'message': 'Supply explicit resolved execution configurations.'}]}
    for index, config in enumerate(configs):
        path = f'configs[{index}]'
        if not isinstance(config, dict):
            diagnose(path, 'execution_config_invalid', 'Execution configuration must be an object; file references are not read here.')
            continue
        found = False
        for key, value in config.items():
            if not isinstance(key, str):
                diagnose(path, 'execution_config_invalid', 'Execution configuration keys must be strings.')
                continue
            if (key in {'roles', 'models', 'profiles', 'experiment_model_profiles', 'model_config', 'critic_config',
                        'fast_extract', 'author_reasoning', 'review_panel', 'standby_review_panel', 'arbiter'}
                    or key.endswith('model_config') or key.endswith('model_configs')):
                if value is not None:
                    found = True
                    profiles(value, path + '.' + key)
        if not found:
            diagnose(path, 'models_not_configured', 'No explicit model profile bodies are configured.')
        compute = config.get('experiment', config.get('experiment_config'))
        if compute is None:
            diagnose(path + '.experiment', 'compute_not_configured', 'No explicit compute engine is configured.')
            continue
        if not isinstance(compute, dict) or not isinstance(compute.get('endpoint'), str):
            diagnose(path + '.experiment', 'compute_identity_missing', 'Resolve an explicit compute configuration with an engine endpoint.')
            continue
        endpoint = compute['endpoint']
        try:
            if endpoint.startswith('ssh://'):
                address = urlsplit(endpoint)
                if (not address.hostname or address.password is not None or address.path or address.query
                        or address.fragment or not 0 < (address.port or 22) <= 65535):
                    raise ValueError('Invalid explicit SSH engine')
            elif endpoint.startswith('unix:///'):
                if endpoint == 'unix:///' or '..' in endpoint.split('/'):
                    raise ValueError('Invalid explicit Unix engine')
            elif not re.fullmatch(r'npipe:////\./pipe/[A-Za-z0-9_.-]+', endpoint):
                raise ValueError('Invalid explicit local engine')
            engine = engine_identity(compute)
        except (ValueError, FrameworkError):
            diagnose(path + '.experiment.endpoint', 'compute_endpoint_invalid', 'Use an explicit local Docker socket or SSH engine endpoint.')
            continue
        resource('engine', engine)
        resource('build', engine + '#build')
        devices = compute.get('gpu_devices', ())
        if not isinstance(devices, (list, tuple)):
            diagnose(path + '.experiment.gpu_devices', 'gpu_devices_unbounded', 'GPU capacity requires an explicit device list; all or a device count cannot identify devices.')
            continue
        for number, device in enumerate(devices):
            if not isinstance(device, str) or not re.fullmatch(r'(?:[0-9]+|GPU-[A-Za-z0-9-]+|MIG-[A-Za-z0-9/-]+)', device):
                diagnose(f'{path}.experiment.gpu_devices[{number}]', 'gpu_identity_invalid', 'Name one explicit authorized GPU or MIG device; all is not a device identity.')
                continue
            resource('gpu', engine + '#gpu:' + device)
    accounts = []
    for group in sorted(groups, key=lambda value: sorted(value['names'])):
        names = sorted(group['names'])
        for endpoint, credential in sorted(group['routes']):
            accounts.append({'account_id': names[0], 'base_url': endpoint, 'credential_env': credential,
                             'capacity': default_account_capacity, 'aliases': names[1:]})
    return {'accounts': accounts, 'resources': [resources[key] for key in sorted(resources)], 'unresolved': unresolved}


def validate_manifest(manifest):
    for category in ('accounts', 'resources'):
        values = manifest.get(category, [])
        if not isinstance(values, list):
            raise FrameworkError('shared_capacity_invalid', category + ' must be an explicit list')
        for value in values:
            if not isinstance(value, dict) or type(value.get('capacity', 1)) is not int or value.get('capacity', 1) < 1:
                raise FrameworkError('shared_capacity_invalid', 'Shared capacity must be a positive integer')
            if category == 'accounts':
                if not all(isinstance(value.get(k), str) and value[k].strip() for k in ('account_id', 'base_url', 'credential_env')):
                    raise FrameworkError('shared_capacity_invalid', 'Accounts require identity, endpoint and explicit credential reference')
                endpoint_identity(value['base_url'])
                if (not isinstance(value.get('aliases', []), list) or any(not isinstance(a, str) or not a for a in value.get('aliases', []))
                        or type(value.get('cooldown_seconds', 60)) not in (int, float) or not math.isfinite(value.get('cooldown_seconds', 60))
                        or value.get('cooldown_seconds', 60) < 0):
                    raise FrameworkError('shared_capacity_invalid', 'Account aliases and cooldown must be explicit finite values')
            elif (value.get('kind') not in {'engine', 'gpu', 'build'} or
                  not all(isinstance(value.get(k), str) and value[k] for k in ('resource_id', 'identity'))):
                raise FrameworkError('shared_capacity_invalid', 'Resources require kind, identity and resource_id')
    return manifest


SCHEMA = '''
CREATE TABLE IF NOT EXISTS sc_resources (resource_key TEXT PRIMARY KEY, kind TEXT NOT NULL, capacity INTEGER NOT NULL, cooldown_seconds REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sc_aliases (alias TEXT PRIMARY KEY, resource_key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sc_cooldowns (resource_key TEXT PRIMARY KEY, until_time REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sc_tickets (sequence INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT UNIQUE NOT NULL,
 database_path TEXT NOT NULL, operation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL, execution_id TEXT NOT NULL,
 owner_json TEXT NOT NULL, resources_json TEXT NOT NULL, group_id TEXT NOT NULL, phase TEXT NOT NULL,
 batch_id TEXT NOT NULL, entry_id TEXT NOT NULL, created REAL NOT NULL, released REAL, release_reason TEXT);
CREATE TABLE IF NOT EXISTS sc_ticket_events (sequence INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT NOT NULL,
 phase TEXT NOT NULL, reason TEXT NOT NULL, proof_json TEXT NOT NULL, created REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS sc_ticket_events_immutable_update BEFORE UPDATE ON sc_ticket_events BEGIN SELECT RAISE(ABORT,'immutable shared capacity event'); END;
CREATE TRIGGER IF NOT EXISTS sc_ticket_events_immutable_delete BEFORE DELETE ON sc_ticket_events BEGIN SELECT RAISE(ABORT,'immutable shared capacity event'); END;
'''


class SharedCapacity:
    def __init__(self, registry_path, *, clock=time.time):
        self.path = Path(registry_path)
        if not self.path.is_absolute():
            raise FrameworkError('shared_capacity_invalid', 'Registry path must be absolute')
        self.clock = clock

    @contextmanager
    def _db(self, *, initialize=False):
        if not initialize and not self.path.is_file():
            raise FrameworkError('shared_capacity_missing', 'The frozen batch registry is unavailable')
        if initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA busy_timeout=30000')
            if initialize:
                conn.executescript(SCHEMA)
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _key(conn, alias):
        value = conn.execute('SELECT resource_key FROM sc_aliases WHERE alias=?', (alias,)).fetchone()
        if value is None:
            raise FrameworkError('shared_resource_unbound', 'No frozen shared capacity mapping for ' + alias)
        return value[0]

    def register(self, manifest):
        validate_manifest(manifest)
        with self._db(initialize=True) as conn:
            for category in ('accounts', 'resources'):
                for item in manifest.get(category, []):
                    account = category == 'accounts'
                    kind = 'account' if account else item['kind']
                    primary = ('account:' + item['account_id']) if account else ('resource:' + item['resource_id'])
                    aliases = ([primary, 'credential:' + canonical([endpoint_identity(item['base_url']), item['credential_env']]),
                                *['account:' + a for a in item.get('aliases', [])]] if account else
                               [primary, kind + ':' + item['identity']])
                    existing = {r[0] for a in aliases for r in conn.execute('SELECT resource_key FROM sc_aliases WHERE alias=?', (a,))}
                    capacities = [dict(conn.execute('SELECT * FROM sc_resources WHERE resource_key=?', (key,)).fetchone()) for key in existing]
                    capacity = item.get('capacity', 1)
                    if any(r['kind'] != kind or r['capacity'] != capacity for r in capacities):
                        raise FrameworkError('shared_capacity_conflict', 'Existing shared capacity cannot be changed by another batch')
                    key = sorted(existing)[0] if existing else primary
                    conn.execute('INSERT OR IGNORE INTO sc_resources VALUES(?,?,?,?)',
                        (key, kind, capacity, item.get('cooldown_seconds', 60) if account else 0))
                    for old in existing - {key}:
                        conn.execute('UPDATE sc_aliases SET resource_key=? WHERE resource_key=?', (key, old))
                        old_cooldown = conn.execute('SELECT until_time FROM sc_cooldowns WHERE resource_key=?', (old,)).fetchone()
                        if old_cooldown:
                            conn.execute('INSERT INTO sc_cooldowns VALUES(?,?) ON CONFLICT(resource_key) DO UPDATE SET until_time=max(until_time,excluded.until_time)', (key, old_cooldown[0]))
                    for alias in [key, *aliases]:
                        conn.execute('INSERT INTO sc_aliases VALUES(?,?) ON CONFLICT(alias) DO UPDATE SET resource_key=excluded.resource_key', (alias, key))

    @staticmethod
    def _facts(ticket):
        path = Path(ticket['database_path'])
        if not path.is_file():
            return None  # Losing a workspace never proves its operation was not sent.
        conn = open_readonly_sqlite(path, timeout=5.0)
        try:
            attempt = conn.execute('SELECT * FROM execution_attempts WHERE operation_id=? AND number=?',
                                   (ticket['operation_id'], ticket['attempt_number'])).fetchone()
            raw = conn.execute('SELECT raw_id,raw_json,created_at FROM execution_raw_responses WHERE operation_id=? AND attempt_number=?',
                               (ticket['operation_id'], ticket['attempt_number'])).fetchone()
            from .operations import get_transport_receipt
            proof_row = get_transport_receipt(conn, ticket['operation_id'], ticket['attempt_number'], ('not_sent',))
            proof_ev = (
                proof_row.get('evidence') if isinstance(proof_row, dict) and 'evidence' in proof_row
                else json.loads(proof_row['evidence_json']) if proof_row and proof_row.get('evidence_json')
                else {}
            )
            owner = conn.execute('SELECT * FROM execution_owner WHERE singleton=1').fetchone()
            execution = conn.execute('SELECT s.desired_control,j.status FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?', (ticket['execution_id'],)).fetchone()
            saved_owner = json.loads(ticket['owner_json'])
            owned = bool(owner and owner['owner_id'] == saved_owner['owner_id'] and owner['epoch'] == saved_owner['epoch'] and owner['expires_at'] > time.time())
            from .operations import OperationService
            from ..providers.resilience import operation_policy, failure, PROTOCOL
            closed_model = False
            if not raw and attempt and attempt['transport_status'] == 'outcome_unknown':
                operation = OperationService(conn).get(ticket['operation_id'])
                policy = operation_policy(conn, operation)
                # Inspect this ticket's attempt, including after a later attempt succeeds.
                scoped = {**operation, 'attempts': [a for a in operation['attempts'] if a['number'] <= ticket['attempt_number']]}
                detail = failure(conn, scoped, policy)
                closed_model = bool(policy.get('protocol') == PROTOCOL and policy.get('enabled') and
                                    detail and detail.get('retryable') and detail.get('transport_closed'))
            captured = json.loads(raw['raw_json']) if raw else {}
            headers = {str(k).lower(): v for k, v in captured.get('headers', {}).items()}
            operation_job = conn.execute('SELECT job_id FROM execution_operations WHERE operation_id=?',
                                         (ticket['operation_id'],)).fetchone()
            from .service import RuntimeService
            retired = RuntimeService(conn).supersession(operation_job[0]) if operation_job else None
            return {'raw': raw['raw_id'] if raw else None, 'closed_model': closed_model, 'status_code': captured.get('status_code'),
                    'retry_after': headers.get('retry-after'), 'captured_at': raw['created_at'] if raw else None,
                    'not_sent': bool(attempt and attempt['transport_status'] == 'not_sent' and proof_ev.get('proof')),
                    'attempt': bool(attempt), 'owned': owned, 'supersession': retired,
                    'cancelled': bool(execution and (execution['desired_control'] in {'pause', 'stop'} or execution['status'] in {'completed', 'stopped', 'failed'}))}
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def _reconcile(self, conn):
        for ticket in conn.execute("SELECT * FROM sc_tickets WHERE phase IN ('waiting','active')").fetchall():
            facts = self._facts(ticket)
            if facts is None:
                continue
            if facts['status_code'] == 429:
                for resource in json.loads(ticket['resources_json']):
                    key = self._key(conn, resource)
                    descriptor = conn.execute('SELECT kind,cooldown_seconds FROM sc_resources WHERE resource_key=?', (key,)).fetchone()
                    if descriptor['kind'] == 'account':
                        captured = datetime.fromisoformat(facts['captured_at'].replace('Z', '+00:00')).timestamp()
                        until = _retry_at(facts['retry_after'], captured, descriptor['cooldown_seconds'])
                        conn.execute('INSERT INTO sc_cooldowns VALUES(?,?) ON CONFLICT(resource_key) DO UPDATE SET until_time=max(until_time,excluded.until_time)', (key, until))
            reason = ('raw_captured' if facts['raw'] else 'confirmed_not_sent' if facts['not_sent'] else
                      'authorized_closed_model_transfer' if facts.get('closed_model') else
                      'superseded_unsent' if not facts['attempt'] and facts.get('supersession') else
                      'unclaimed_owner_left' if not facts['attempt'] and not facts['owned'] and (ticket['phase'] == 'active' or facts['cancelled']) else None)
            if reason:
                conn.execute("UPDATE sc_tickets SET phase='released',released=?,release_reason=? WHERE ticket_id=?", (self.clock(), reason, ticket['ticket_id']))
                conn.execute('INSERT INTO sc_ticket_events(ticket_id,phase,reason,proof_json,created) VALUES(?,?,?,?,?)',
                    (ticket['ticket_id'], 'released', reason, canonical(facts), self.clock()))

    def acquire(self, local, operation_id, attempt_number, aliases, binding, *, job_id, parent_operation_id=None):
        context = require_job(local, job_id)
        from .service import RuntimeService
        RuntimeService(local).assert_job_dispatchable(job_id)
        database = database_path(local)
        identity = 'shared-' + digest([database, operation_id, attempt_number])
        with self._db() as conn:
            self._reconcile(conn)
            resources = sorted({self._key(conn, alias) for alias in aliases})
            prior = conn.execute('SELECT * FROM sc_tickets WHERE ticket_id=?', (identity,)).fetchone()
            group = identity
            if parent_operation_id:
                parent = conn.execute("SELECT * FROM sc_tickets WHERE database_path=? AND operation_id=? AND execution_id=? AND phase='active' ORDER BY sequence DESC LIMIT 1", (database, parent_operation_id, context['execution_id'])).fetchone()
                if parent:
                    group = parent['group_id']
            if prior and prior['phase'] == 'active':
                if prior['owner_json'] != canonical(context['owner_token']):
                    raise RuntimeControlError('outcome_unknown', 'Original shared slot still belongs to its unresolved R2 operation')
                return identity
            if prior and prior['phase'] == 'released':
                if prior['release_reason'] not in {'local_claim_refused', 'unclaimed_owner_left', 'superseded_unsent'}:
                    raise FrameworkError('shared_capacity_released', 'A released sent attempt cannot acquire another dispatch slot')
                facts = self._facts(prior)
                if facts is None or facts['attempt']:
                    raise RuntimeControlError('outcome_unknown', 'Unclaimed recovery requires proof that no R2 attempt exists')
                conn.execute("UPDATE sc_tickets SET phase='waiting',owner_json=?,released=NULL,release_reason=NULL WHERE ticket_id=?",
                             (canonical(context['owner_token']), identity))
                conn.execute('INSERT INTO sc_ticket_events(ticket_id,phase,reason,proof_json,created) VALUES(?,?,?,?,?)',
                    (identity, 'waiting', 'resume_unclaimed_attempt', canonical({'previous_release': prior['release_reason'], 'owner': context['owner_token']}), self.clock()))
            conn.execute("INSERT OR IGNORE INTO sc_tickets(ticket_id,database_path,operation_id,attempt_number,execution_id,owner_json,resources_json,group_id,phase,batch_id,entry_id,created) VALUES(?,?,?,?,?,?,?,?,'waiting',?,?,?)",
                (identity, database, operation_id, attempt_number, context['execution_id'], canonical(context['owner_token']), canonical(resources), group, binding['batch_id'], binding['entry_id'], self.clock()))
            if prior is None:
                conn.execute('INSERT INTO sc_ticket_events(ticket_id,phase,reason,proof_json,created) VALUES(?,?,?,?,?)',
                    (identity, 'waiting', 'enqueued', canonical({'operation_id': operation_id, 'attempt_number': attempt_number, 'resources': resources}), self.clock()))
            ticket = conn.execute('SELECT * FROM sc_tickets WHERE ticket_id=?', (identity,)).fetchone()
            waiting = conn.execute("SELECT * FROM sc_tickets WHERE phase='waiting' AND sequence<?", (ticket['sequence'],)).fetchall()
            active = conn.execute("SELECT * FROM sc_tickets WHERE phase='active'").fetchall()
            def keys(item):
                return {self._key(conn, key) for key in json.loads(item['resources_json'])}
            reason, retry_at, blocked_by = None, None, []
            for key in resources:
                limit = conn.execute('SELECT capacity FROM sc_resources WHERE resource_key=?', (key,)).fetchone()[0]
                cooldown = conn.execute('SELECT until_time FROM sc_cooldowns WHERE resource_key=?', (key,)).fetchone()
                if cooldown and cooldown[0] > self.clock():
                    reason, retry_at = 'account_cooldown', max(retry_at or 0, cooldown[0])
                if len({a['group_id'] for a in active if key in keys(a) and a['group_id'] != group}) >= limit:
                    reason = reason or 'shared_capacity_full'
                owned = any(a['group_id'] == group and key in keys(a) for a in active)
                if not owned and any(key in keys(w) and w['group_id'] != group for w in waiting):
                    reason = reason or 'fifo_wait'
                blocked_by.extend({'account_or_resource': key, 'entry_id': item['entry_id'],
                    'execution_id': item['execution_id'], 'operation_id': item['operation_id'],
                    'ticket_id': item['ticket_id'], 'phase': item['phase']}
                    for item in [*active, *waiting] if key in keys(item) and item['group_id'] != group)
            if not reason:
                conn.execute("UPDATE sc_tickets SET phase='active',owner_json=?,group_id=? WHERE ticket_id=?", (canonical(context['owner_token']), group, identity))
                conn.execute('INSERT INTO sc_ticket_events(ticket_id,phase,reason,proof_json,created) VALUES(?,?,?,?,?)',
                    (identity, 'active', 'capacity_granted_before_local_claim', canonical({'owner': context['owner_token'], 'group_id': group}), self.clock()))
        if reason:
            error = RuntimeControlError('retry_waiting', 'Shared capacity waits for the original FIFO ticket: ' + reason)
            error.diagnostics = {'shared_capacity': {'ticket_id': identity, 'reason': reason, 'retry_at': retry_at,
                                  'blocked_by': blocked_by, 'registry_path': str(self.path)}}
            raise error
        return identity

    def release(self, local, operation_id, *, unclaimed=False):
        database = database_path(local)
        with self._db() as conn:
            self._reconcile(conn)
            if unclaimed:
                owner = (current_context(local) or {}).get('owner_token')
                for ticket in conn.execute("SELECT * FROM sc_tickets WHERE database_path=? AND operation_id=? AND phase='active'", (database, operation_id)).fetchall():
                    facts = self._facts(ticket)
                    if facts and not facts['attempt'] and ticket['owner_json'] == canonical(owner):
                        conn.execute("UPDATE sc_tickets SET phase='released',released=?,release_reason='local_claim_refused' WHERE ticket_id=?", (self.clock(), ticket['ticket_id']))
                        conn.execute('INSERT INTO sc_ticket_events(ticket_id,phase,reason,proof_json,created) VALUES(?,?,?,?,?)',
                            (ticket['ticket_id'], 'released', 'local_claim_refused', canonical(facts), self.clock()))

    def cooldown(self, alias, retry_after):
        with self._db() as conn:
            key = self._key(conn, alias)
            fallback = conn.execute('SELECT cooldown_seconds FROM sc_resources WHERE resource_key=?', (key,)).fetchone()[0]
            until = _retry_at(retry_after, self.clock(), fallback)
            conn.execute('INSERT INTO sc_cooldowns VALUES(?,?) ON CONFLICT(resource_key) DO UPDATE SET until_time=max(until_time,excluded.until_time)', (key, until))

    def resume_ready(self, execution_id, database=None):
        """Only a dispatchable original capacity wait is eligible for automatic resume."""
        with self._db() as conn:
            self._reconcile(conn)
            tickets = conn.execute("SELECT * FROM sc_tickets WHERE phase='waiting' ORDER BY sequence").fetchall()
            active = conn.execute("SELECT * FROM sc_tickets WHERE phase='active'").fetchall()
            def keys(item):
                return {self._key(conn, key) for key in json.loads(item['resources_json'])}
            for ticket in tickets:
                if ticket['execution_id'] != execution_id or database and ticket['database_path'] != database:
                    continue
                ready = True
                for key in keys(ticket):
                    limit = conn.execute('SELECT capacity FROM sc_resources WHERE resource_key=?', (key,)).fetchone()[0]
                    cooling = conn.execute('SELECT until_time FROM sc_cooldowns WHERE resource_key=?', (key,)).fetchone()
                    if cooling and cooling[0] > self.clock():
                        ready = False
                    if len({a['group_id'] for a in active if key in keys(a) and a['group_id'] != ticket['group_id']}) >= limit:
                        ready = False
                    owned = any(a['group_id'] == ticket['group_id'] and key in keys(a) for a in active)
                    if not owned and any(w['sequence'] < ticket['sequence'] and key in keys(w) and w['group_id'] != ticket['group_id'] for w in tickets):
                        ready = False
                if ready:
                    return True
        return False


def register_manifest(registry_path, manifest):
    SharedCapacity(registry_path).register(manifest)


def wait_projection(registry_path, execution_id):
    """Read-only diagnostics; elapsed time never authorizes ticket retirement."""
    path = Path(registry_path)
    if not path.is_file():
        return []
    with readonly_connection(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sc_tickets'").fetchone():
            return []
        tickets = [dict(t) for t in conn.execute("SELECT * FROM sc_tickets WHERE phase IN ('waiting','active') ORDER BY sequence")]
        result = []
        for ticket in tickets:
            if ticket['execution_id'] != execution_id or ticket['phase'] != 'waiting':
                continue
            keys = {SharedCapacity._key(conn, k) for k in json.loads(ticket['resources_json'])}
            blockers = [t for t in tickets if t['group_id'] != ticket['group_id'] and
                (t['phase']=='active' or t['sequence'] < ticket['sequence']) and
                keys & {SharedCapacity._key(conn, k) for k in json.loads(t['resources_json'])}]
            cooldowns = [dict(c) for k in keys for c in conn.execute('SELECT resource_key,until_time FROM sc_cooldowns WHERE resource_key=? AND until_time>?', (k,time.time()))]
            result.append({'wait_type':'account_cooldown' if cooldowns else 'shared_capacity',
                'operation_id':ticket['operation_id'], 'ticket_id':ticket['ticket_id'], 'accounts_or_resources':sorted(keys),
                'queued_at_epoch':ticket['created'], 'elapsed_queue_seconds':max(0.0,time.time()-ticket['created']),
                'cooldowns':cooldowns, 'blocked_by':[{k:b[k] for k in ('entry_id','execution_id','operation_id','ticket_id','phase')} for b in blockers]})
        return result


def account_blocks(conn, execution_id=None):
    """Provider receipts identify account failures; source prose/HTTP never does."""
    from .store import has_table, rows
    from .operations import OperationService
    from ..providers.resilience import failure, operation_policy
    if not has_table(conn, 'execution_operations'):
        return []
    saved = rows(conn, 'SELECT operation_id FROM execution_operations' +
                 (' WHERE execution_id=?' if execution_id else ''), (execution_id,) if execution_id else ())
    blocked = []
    account_codes = {'invalid_api_key','authentication_error','insufficient_quota','quota_exceeded',
                     'billing_hard_limit_reached','credit_balance_too_low','insufficient_balance'}
    for item in saved:
        operation = OperationService(conn).get(item['operation_id'])
        if operation['profile'].get('effect_type'):
            continue
        detail = failure(conn, operation, operation_policy(conn, operation))
        if detail and (detail.get('http_status') in {401,402,403} or account_codes.intersection(detail.get('provider_error_codes', []))):
            blocked.append({'operation_id':operation['operation_id'], 'execution_id':operation['execution_id'],
                            'account_id':operation['profile'].get('account_id'),
                            'base_url':endpoint_identity(operation['profile']['base_url']),
                            'credential_env':operation['profile'].get('credential_env'), 'evidence':detail})
    return blocked


def affected_account_blocks(config, blocked):
    accounts = defaults_for_configs([config])['accounts']
    return [b for b in blocked if any(b['account_id'] in {a['account_id'], *a.get('aliases', [])} or
            (b.get('base_url'), b.get('credential_env')) == (endpoint_identity(a['base_url']), a['credential_env'])
            for a in accounts)]


def _retry_at(retry_after, captured, fallback):
    try:
        until = captured + max(0, float(retry_after))
    except (TypeError, ValueError):
        try:
            value = parsedate_to_datetime(str(retry_after))
            until = value.replace(tzinfo=timezone.utc).timestamp() if value.tzinfo is None else value.timestamp()
        except (TypeError, ValueError, OverflowError):
            until = captured + fallback
    return until if math.isfinite(until) else captured + fallback


def binding_for(conn, job_id):
    context = require_job(conn, job_id)
    execution = RuntimeService(conn).get_execution(context['execution_id'])
    binding = execution['config'].get('batch_binding')
    if not binding:
        return None
    from .batch import read_binding
    read_binding(binding, workspace=Path(database_path(conn)).parent)
    return binding, execution['config']


def model_gate(conn, job_id, profile):
    bound = binding_for(conn, job_id)
    if bound is None:
        return None
    binding, config = bound
    queue = SharedCapacity(binding['registry_path'])
    alias = 'credential:' + canonical([endpoint_identity(profile.base_url), profile.credential_env])
    with queue._db() as shared:
        if queue._key(shared, alias) != queue._key(shared, 'account:' + profile.account_id):
            raise FrameworkError('shared_account_unbound', 'The frozen profile account and credential reference disagree')
    return queue, binding, [alias]


def effect_gate(conn, job_id, definition):
    bound = binding_for(conn, job_id)
    if bound is None or definition['kind'] not in {'docker', 'local_process', 'environment_probe', 'environment_prepare'}:
        return None
    binding, config = bound
    request = definition['request']
    from ..experiments.bindings import effective_config
    actual = request.get('config') or effective_config(conn, job_id=job_id).get('experiment') or {}
    engine = engine_identity(actual)
    aliases = ['engine:' + engine]
    if definition['kind'] == 'environment_prepare':
        aliases.append('build:' + engine + '#build')
    program = request.get('program', {})
    gpus = program.get('gpu_devices', request.get('gpu_devices', request.get('recipe', {}).get('gpu_devices', [])))
    aliases.extend('gpu:' + engine + '#gpu:' + device for device in gpus)
    parent = program.get('commitment_id')
    return SharedCapacity(binding['registry_path']), binding, aliases, parent


def release_operation(conn, operation_id):
    """Capture may finish after control changes; proof inspection grants no dispatch."""
    operation = conn.execute('SELECT execution_id FROM execution_operations WHERE operation_id=?', (operation_id,)).fetchone()
    if not operation:
        return
    execution = RuntimeService(conn).get_execution(operation[0])
    binding = execution['config'].get('batch_binding') if execution else None
    if binding:
        from .batch import read_binding
        read_binding(binding, workspace=Path(database_path(conn)).parent)
        SharedCapacity(binding['registry_path']).release(conn, operation_id)


def resume_ready(binding, execution_id, *, workspace=None):
    from .batch import read_binding
    read_binding(binding, workspace=workspace)
    database = str((Path(workspace) / 'research.db').resolve()) if workspace else None
    return SharedCapacity(binding['registry_path']).resume_ready(execution_id, database)


def _parse_retry_after_seconds(retry_after, now: float, fallback: float) -> float:
    if retry_after is None:
        return fallback
    try:
        delay = float(retry_after)
        return max(0.0, delay) if math.isfinite(delay) else fallback
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(str(retry_after))
            target = parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
            delta = target - time.time()
            return max(0.0, delta) if math.isfinite(delta) else fallback
        except (TypeError, ValueError, OverflowError):
            return fallback


class _AccountLimitState:
    def __init__(self, max_capacity: int):
        self.max_capacity = max_capacity
        self.limit = max_capacity
        self.in_flight = 0
        self.cooldown_until = 0.0
        self.success_streak = 0

    def snapshot(self, account_key: str, now: float) -> dict:
        return {
            "account_key": account_key,
            "max_capacity": self.max_capacity,
            "limit": self.limit,
            "in_flight": self.in_flight,
            "cooldown_until": self.cooldown_until,
            "cooldown_remaining": max(0.0, self.cooldown_until - now),
            "success_streak": self.success_streak,
        }


class AsyncAccountLimiter:
    """In-process per-account async semaphore + AIMD 429 rate-limit controller.

    Single-process runs use this limiter to bound intra-process concurrency and
    apply AIMD backoff/recovery without cross-DB SharedCapacity._reconcile scans.
    """

    def __init__(
        self,
        *,
        default_capacity: int = 6,
        default_cooldown_seconds: float = 5.0,
        recovery_successes: int = 2,
        clock=time.monotonic,
        sleep=asyncio.sleep,
    ):
        if type(default_capacity) is not int or default_capacity < 1:
            raise FrameworkError("shared_capacity_invalid", "Default account capacity must be a positive integer")
        if type(default_cooldown_seconds) not in (int, float) or not math.isfinite(default_cooldown_seconds) or default_cooldown_seconds < 0:
            raise FrameworkError("shared_capacity_invalid", "Default cooldown must be a finite non-negative number")
        if type(recovery_successes) is not int or recovery_successes < 1:
            raise FrameworkError("shared_capacity_invalid", "Recovery threshold must be a positive integer")
        self.default_capacity = default_capacity
        self.default_cooldown_seconds = float(default_cooldown_seconds)
        self.recovery_successes = recovery_successes
        self.clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._accounts: dict[str, _AccountLimitState] = {}
        self._loop_sync: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Condition]] = weakref.WeakKeyDictionary()

    def _state(self, account_key: str, capacity: int | None = None) -> _AccountLimitState:
        with self._lock:
            state = self._accounts.get(account_key)
            if state is None:
                cap = self.default_capacity if capacity is None else capacity
                if type(cap) is not int or cap < 1:
                    raise FrameworkError("shared_capacity_invalid", "Account capacity must be a positive integer")
                state = _AccountLimitState(cap)
                self._accounts[account_key] = state
            elif capacity is not None:
                if type(capacity) is not int or capacity < 1:
                    raise FrameworkError("shared_capacity_invalid", "Account capacity must be a positive integer")
                old_max = state.max_capacity
                state.max_capacity = capacity
                if state.limit == old_max:
                    state.limit = capacity
                else:
                    state.limit = min(state.limit, capacity)
            return state

    def _loop_primitives(self, account_key: str, capacity: int | None = None):
        state = self._state(account_key, capacity=capacity)
        loop = asyncio.get_running_loop()
        with self._lock:
            per_loop = self._loop_sync.get(loop)
            if per_loop is None:
                per_loop = {}
                self._loop_sync[loop] = per_loop
            cond = per_loop.get(account_key)
            if cond is None:
                cond = asyncio.Condition()
                per_loop[account_key] = cond
        return state, cond

    def configure(self, account_key: str, *, capacity: int) -> dict:
        state = self._state(account_key, capacity=capacity)
        return state.snapshot(account_key, self.clock())

    def state(self, account_key: str) -> dict:
        return self._state(account_key).snapshot(account_key, self.clock())

    def record_success(self, account_key: str) -> dict:
        with self._lock:
            state = self._accounts.get(account_key)
            if state is None:
                state = _AccountLimitState(self.default_capacity)
                self._accounts[account_key] = state
            state.success_streak += 1
            if state.limit < state.max_capacity and state.success_streak >= self.recovery_successes:
                state.limit = min(state.max_capacity, state.limit + 1)
                state.success_streak = 0
            return state.snapshot(account_key, self.clock())

    def record_rate_limit(self, account_key: str, *, retry_after=None) -> dict:
        now = self.clock()
        delay = _parse_retry_after_seconds(retry_after, now, self.default_cooldown_seconds)
        with self._lock:
            state = self._accounts.get(account_key)
            if state is None:
                state = _AccountLimitState(self.default_capacity)
                self._accounts[account_key] = state
            state.limit = max(1, state.limit // 2)
            state.success_streak = 0
            state.cooldown_until = max(state.cooldown_until, now + delay)
            return state.snapshot(account_key, now)

    @asynccontextmanager
    async def acquire(self, account_key: str, *, capacity: int | None = None):
        state, cond = self._loop_primitives(account_key, capacity=capacity)
        while True:
            delay = 0.0
            async with cond:
                now = self.clock()
                with self._lock:
                    cooldown_until = state.cooldown_until
                    limit = state.limit
                    in_flight = state.in_flight
                    if cooldown_until > now:
                        delay = cooldown_until - now
                    elif in_flight < limit:
                        state.in_flight += 1
                        snapshot = state.snapshot(account_key, now)
                        break
                if delay == 0.0:
                    await cond.wait()
                    continue
            if delay > 0.0:
                await self._sleep(delay)
        try:
            yield snapshot
        finally:
            async with cond:
                with self._lock:
                    state.in_flight = max(0, state.in_flight - 1)
                cond.notify_all()
