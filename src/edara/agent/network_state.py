"""Per-request durable reservations for external research reads."""
from __future__ import annotations

from .store_v2 import CommitBatch, ObjectCodec, StateRef, StateStoreError, StateUpdate, digest

NETWORK_SCHEMA = 'edara.agent-network-operation/v1'
PREPARATION_NETWORK_SCHEMA = 'edara.agent-network-operation/v2'


class NetworkBudgetExceeded(StateStoreError):
    """The saved non-model resource ceiling prevents further execution."""


def validate_network_operation(value):
    fields = {'schema_version', 'operation_id', 'invocation_id', 'request_sha256', 'phase',
              'source_state_ref', 'reserved_bytes', 'received_bytes', 'outcome'}
    if isinstance(value, dict) and value.get('schema_version') == PREPARATION_NETWORK_SCHEMA:
        fields.add('operation_kind')
        if value.get('operation_kind') not in {'preparation_data', 'preparation_dependency'}:
            raise StateStoreError('Unregistered preparation network operation.')
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] not in {NETWORK_SCHEMA, PREPARATION_NETWORK_SCHEMA}:
        raise StateStoreError('Network operation fields differ.')
    StateRef.parse(value['source_state_ref'])
    if (value['phase'] not in {'prepared', 'received'} or not value['invocation_id']
            or any(type(value[k]) is not int or value[k] < 0 for k in ('reserved_bytes', 'received_bytes'))
            or value['operation_id'] != 'network-' + digest({k:value[k] for k in ('invocation_id', 'request_sha256')})):
        raise StateStoreError('Network identity, phase or byte count is invalid.')
    if value['phase'] == 'prepared' and (value['received_bytes'] or value['outcome'] is not None):
        raise StateStoreError('Network reservation cannot claim a result.')
    if value['phase'] == 'received' and value['outcome'] not in {'success', 'failed', 'uncertain'}:
        raise StateStoreError('Network result must preserve its delivery outcome.')
    return value


NETWORK_CODEC = ObjectCodec('network_operation', NETWORK_SCHEMA, validate_network_operation, 'artifact_json')
PREPARATION_NETWORK_CODEC = ObjectCodec('network_operation', PREPARATION_NETWORK_SCHEMA, validate_network_operation, 'artifact_json')

def preparation_category(view, invocation_id):
    prepared = view.get('skill_invocations', invocation_id)
    capability = None if prepared is None else prepared['invocation']['capability_id']
    return {'preparation.acquire': 'preparation_data', 'preparation.environment': 'preparation_dependency'}.get(capability)



def network_usage(view):
    rows = [view.read_object(ref) for _, ref in view.references('network_operations')]
    return dict(network_requests=len(rows), download_bytes=sum(
        r['reserved_bytes'] if r['phase'] == 'prepared' or r['outcome'] == 'uncertain' else r['received_bytes'] for r in rows))


def validate_network_transition(view, batch):
    from .run_control import control_config
    for update in batch.updates:
        if update.collection != 'network_operations':
            continue
        row = validate_network_operation(view.read_object(update.value))
        if update.value.kind != 'network_operation' or update.key != row['operation_id']:
            raise StateStoreError('Network collection binding differs.')
        old = view.get('network_operations', update.key)
        category=preparation_category(view,row['invocation_id'])
        if ((category is not None and (row['schema_version']!=PREPARATION_NETWORK_SCHEMA or row.get('operation_kind')!=category))
                or (row['schema_version']==PREPARATION_NETWORK_SCHEMA and row['operation_kind']!=category)):
            raise StateStoreError('Network operation category differs from its native capability.')
        if old is None:
            from .task_state import read_task_root
            root = read_task_root(view)
            control = view.get('run_control', 'current')
            from .evidence_pair_evaluation import permitted_call
            model_call = view.get('model_calls', row['invocation_id'])
            evaluation = (control is not None and control['status'] == 'paused' and model_call is not None
                and permitted_call(view, model_call))
            if (not root['permission_ceiling']['network'] or control is None or (control['status'] != 'running' and not evaluation)
                    or row['phase'] != 'prepared' or row['source_state_ref'] != view.state_ref.as_dict()):
                raise StateStoreError('Network request lacks an active authorized task.')
            model_call = view.get('model_calls', row['invocation_id'])
            if model_call is not None:
                native_unsent = view.get('connection_recovery',row['invocation_id']) is not None
                if model_call['phase'] != ('prepared' if native_unsent else 'dispatched') or row['reserved_bytes'] != 0:
                    raise StateStoreError('Model connection must bind its permitted call phase without a download reservation.')
            else:
                preparation = view.get('skill_invocations', row['invocation_id'])
                if (preparation is None or view.reference('executions', row['invocation_id']) is not None
                        or 'network' not in preparation['invocation']['granted_permissions']):
                    raise StateStoreError('The active Skill lacks its explicit network permission.')
            from .run_control import run_usage
            limits, usage = control_config(view)['limits'], run_usage(view)
            pending = [view.read_object(u.value) for u in batch.updates if u.collection == 'network_operations'
                       and view.reference('network_operations',u.key) is None]
            if (usage['network_requests'] + len(pending) > limits['max_network_requests']
                    or usage['download_bytes'] + sum(r['reserved_bytes'] for r in pending) > limits['max_download_bytes']):
                raise NetworkBudgetExceeded('Network request or download budget is exhausted.')
        elif (old['phase'] != 'prepared' or row['phase'] != 'received'
              or row['schema_version'] != old['schema_version'] or row.get('operation_kind') != old.get('operation_kind')
              or any(row[k] != old[k] for k in ('invocation_id','request_sha256','source_state_ref','reserved_bytes'))):
            raise StateStoreError('Network result cannot rewrite or repeat its reservation.')


class NetworkJournal:
    def __init__(self, store):
        if validate_network_transition not in store._validators.values():
            raise StateStoreError('Network journal requires its registered domain validator.')
        self.store = store

    def prepare(self, invocation_id, request, *, byte_limit):
        view = self.store.view()
        identity = dict(invocation_id=invocation_id, request_sha256=digest(request))
        key = 'network-' + digest(identity)
        if view.reference('network_operations', key) is not None:
            raise StateStoreError('Existing network attempt must be reconciled, not silently resent.')
        row = dict(schema_version=NETWORK_SCHEMA, operation_id=key, **identity, phase='prepared',
                   source_state_ref=view.state_ref.as_dict(), reserved_bytes=byte_limit, received_bytes=0, outcome=None)
        category = preparation_category(view, invocation_id)
        if category is not None:
            row.update(schema_version=PREPARATION_NETWORK_SCHEMA, operation_kind=category)
        ref = self.store.put_object('network_operation', row)
        self.store.commit(view.state_ref, CommitBatch((StateUpdate('network_operations', key, ref),), reason='network_prepared'))
        return key

    def receive(self, key, *, byte_count, outcome):
        view = self.store.view()
        old = view.get('network_operations', key)
        if old is None:
            raise StateStoreError('Unknown network reservation.')
        row = old | dict(phase='received', received_bytes=byte_count, outcome=outcome)
        ref = self.store.put_object('network_operation', row)
        self.store.commit(view.state_ref, CommitBatch((StateUpdate('network_operations', key, ref),), reason='network_received'))
        if byte_count > old['reserved_bytes']:
            raise StateStoreError('Network transfer exceeded its byte reservation; actual usage was saved.')


class NetworkTransport:
    """Injected at each HTTP open, including adapter retries; no global patches."""
    def __init__(self, store):
        self.journal = NetworkJournal(store)
        self.invocation_id = None

    def bind_execution(self, invocation_id):
        self.invocation_id = invocation_id

    def open(self, opener, request, *, timeout, max_bytes=8 * 1024 * 1024, capture_http_errors=False):
        from urllib.request import HTTPRedirectHandler
        transport = self

        if self.invocation_id is None:
            raise StateStoreError('Network transport lacks a bound Skill invocation.')
        # Keep specialized redirect validation in the supplied opener. Patch
        # its handler instance locally, never urllib or process-wide handlers.
        for handler in opener.handlers:
            if isinstance(handler, HTTPRedirectHandler):
                original = handler.redirect_request
                def tracked(req, fp, code, msg, headers, newurl, original=original):
                    redirected = original(req, fp, code, msg, headers, newurl)
                    if redirected is not None:
                        transport._redirect(newurl)
                    return redirected
                if not getattr(handler, '_edara_metered', False):
                    handler.redirect_request = tracked
                    handler._edara_metered = True
        key, max_bytes = self._prepare(request.full_url, max_bytes)
        try:
            response = opener.open(request, timeout=timeout)
        except __import__('urllib.error',fromlist=['HTTPError']).HTTPError as error:
            if not capture_http_errors:
                self.journal.receive(key, byte_count=0, outcome='failed')
                raise
            response=error
        except BaseException:
            self.journal.receive(key, byte_count=0, outcome='failed')
            raise
        return _MeteredResponse(response, self.journal, key, max_bytes)

    def _prepare(self, url, byte_limit):
        from .cooperative_pause import check_pause
        check_pause()
        view = self.journal.store.view()
        pending = [view.read_object(ref) for _, ref in view.references('network_operations')
                   if view.read_object(ref)['phase'] == 'prepared']
        if pending:
            raise StateStoreError('A network request has an uncertain result; reconcile it before more reads.')
        from .run_control import control_config
        remaining = control_config(view)['limits']['max_download_bytes'] - network_usage(view)['download_bytes']
        if remaining <= 0:
            raise NetworkBudgetExceeded('Network download budget is exhausted.')
        byte_limit = min(byte_limit, remaining)
        key = self.journal.prepare(self.invocation_id, {'url':url, 'attempt':len(view.references('network_operations'))},
                                   byte_limit=byte_limit)
        return key, byte_limit

    def _redirect(self, url):
        view = self.journal.store.view()
        key = self.journal.prepare(self.invocation_id, {'url':url, 'redirect':len(view.references('network_operations'))}, byte_limit=0)
        self.journal.receive(key, byte_count=0, outcome='success')


class _MeteredResponse:
    def __init__(self, response, journal, key, limit):
        self.response, self.journal, self.key, self.limit = response, journal, key, limit
        self.bytes = 0
        self.closed = False

    def __getattr__(self, name):
        return getattr(self.response, name)

    def read(self, size=-1):
        remaining = max(0, self.limit - self.bytes) + 1
        value = self.response.read(remaining if size < 0 else min(size, remaining))
        self.bytes += len(value)
        if self.bytes > self.limit:
            raise StateStoreError('Network body exceeds its reserved byte limit.')
        return value

    def __enter__(self):
        return self

    def __exit__(self, typ, error, traceback):
        try:
            self.response.close()
        finally:
            if not self.closed:
                self.closed = True
                self.journal.receive(self.key, byte_count=self.bytes, outcome='success' if typ is None else 'failed')
