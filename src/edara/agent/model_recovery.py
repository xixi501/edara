"""Bounded replacement of an interrupted model generation, never an experiment."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes

POLICY_SCHEMA = 'edara.agent-model-recovery-policy/v1'
SCHEMA = 'edara.agent-model-interruption/v1'
TRANSFER_SCHEMA = 'edara.agent-model-transfer-bytes/v1'
CALL_SCHEMA = 'edara.agent-model-call/v2'
AUTHORIZATION_SCHEMA = 'edara.agent-model-replacement-authorization/v1'
DEFAULT_POLICY = dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[5, 30])


def validate_policy(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'retry_delays_seconds'}
            or value['schema_version'] != POLICY_SCHEMA
            or not isinstance(value['retry_delays_seconds'], list)
            or not 1 <= len(value['retry_delays_seconds']) <= 3
            or any(type(n) is not int or not 1 <= n <= 300 for n in value['retry_delays_seconds'])):
        raise StateStoreError('Model recovery requires explicit bounded retry delays.')
    return value


def policy(view):
    from .task_state import read_task_root
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    value = config.get('model_call_recovery')
    return None if value is None else validate_policy(value)


def _time(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise StateStoreError('Model recovery timestamp is invalid.')


def validate_interruption(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'call_id', 'request_ref', 'transfer_ref', 'ended_at'}
            or value['schema_version'] != SCHEMA):
        raise StateStoreError('Model interruption fields differ.')
    ObjectRef.parse(value['request_ref'])
    ref = ObjectRef.parse(value['transfer_ref'])
    if ref.kind != 'model_transfer' or ref.object_schema != TRANSFER_SCHEMA:
        raise StateStoreError('Model interruption lacks its original transfer bytes.')
    _time(value['ended_at'])
    return value


def validate_authorization(value):
    if (not isinstance(value, dict) or set(value) != {
            'schema_version', 'source_state_ref', 'previous_ref', 'replacement_call_id', 'reason'}
            or value['schema_version'] != AUTHORIZATION_SCHEMA
            or not isinstance(value['reason'], str) or not value['reason'].strip()
            or not isinstance(value['replacement_call_id'], str) or not value['replacement_call_id']):
        raise StateStoreError('Replacement requires an explicit, recorded authorization.')
    StateRef.parse(value['source_state_ref'])
    if ObjectRef.parse(value['previous_ref']).kind != 'model_call':
        raise StateStoreError('Replacement authorization lacks its original call.')
    return value


CODECS = (ObjectCodec('model_replacement_authorization', AUTHORIZATION_SCHEMA, validate_authorization),
          ObjectCodec('model_interruption', SCHEMA, validate_interruption),
          ObjectCodec('model_transfer', TRANSFER_SCHEMA, lambda value: value, 'bytes'))


def transfer(view, row):
    value = json.loads(view.read_blob(ObjectRef.parse(row['transfer_ref'])))
    if (value['call_id'] != row['call_id'] or value['request_ref'] != row['request_ref']
            or value['status'] not in {'interrupted', 'unknown'}
            or value['model_request_write_started'] is not True):
        raise StateStoreError('Interruption does not bind an ended, dispatched transfer.')
    raw = base64.b64decode(value['partial_response_base64'] or '', validate=True)
    if len(raw) != value['received_bytes'] or hashlib.sha256(raw).hexdigest() != value['received_sha256']:
        raise StateStoreError('Interrupted response bytes differ from their diagnostic.')
    if value['status'] == 'unknown':
        if (value.get('phase') != 'unknown' or value.get('errors') != []
                or not isinstance(value.get('reason'), str) or not value['reason'].strip()):
            raise StateStoreError('Unknown dispatch recovery requires an explicit reason.')
    return value


def retryable(value):
    if value.get('status') == 'unknown':
        return (
            value.get('phase') == 'unknown'
            and value.get('model_request_write_started') is True
            and not value.get('partial_response_base64')
            and value.get('received_bytes') == 0
        )
    # A terminal 5xx generation error can use the same bounded replacement;
    # HTTP rejections, certificate/config errors and scientific output cannot.
    errors = value.get('errors', [])
    if errors and all(e.get('type') == 'ProviderStreamError' for e in errors):
        from edara.llm.transfer_diagnostics import transient_stream_error
        return (value.get('http_status') == 200 and value.get('phase') == 'body'
                and transient_stream_error(base64.b64decode(value['partial_response_base64'], validate=True)) is not None)
    return (value.get('http_status') in (None, 200) and value.get('phase') in {'request_write', 'response_headers', 'body'}
            and bool(errors) and all(e.get('type') in {
                'ConnectionResetError', 'ConnectionAbortedError', 'BrokenPipeError',
                'TimeoutError', 'IncompleteRead', 'RemoteDisconnected', 'SSLEOFError'} for e in errors))


def validate_transition(view, batch):
    authorizations = {u.key: u.value for u in batch.updates if u.collection == 'model_replacement_authorizations'}
    replacements = {u.key: view.read_object(u.value) for u in batch.updates
                    if u.collection == 'model_calls' and view.reference('model_calls', u.key) is None
                    and view.read_object(u.value)['schema_version'] == CALL_SCHEMA}
    if set(authorizations) != set(replacements):
        raise StateStoreError('Replacement authorization and call must be committed together.')
    for key, ref in authorizations.items():
        row = validate_authorization(view.read_object(ref))
        if (ref.kind != 'model_replacement_authorization'
                or view.reference('model_replacement_authorizations', key) is not None
                or row['source_state_ref'] != view.state_ref.as_dict()
                or row['replacement_call_id'] != key
                or row['previous_ref'] != replacements[key]['retry']['previous_ref']
                or ref.as_dict() != replacements[key]['retry']['authorization_ref']):
            raise StateStoreError('Replacement authorization differs from its new call.')
    observations = {u.key: u for u in batch.updates if u.collection == 'model_interruptions'}
    transfers = {u.key: u for u in batch.updates if u.collection == 'model_transfers'}
    if set(observations) != set(transfers):
        raise StateStoreError('Model transfer bytes and interruption must be committed together.')
    for update in batch.updates:
        if update.collection != 'model_interruptions':
            continue
        row = validate_interruption(view.read_object(update.value))
        call = view.get('model_calls', update.key)
        if (update.value.kind != 'model_interruption' or row['call_id'] != update.key
                or call is None or call['phase'] != 'dispatched' or row['request_ref'] != call['request_ref']
                or view.reference('model_interruptions', update.key) is not None
                or transfers[update.key].value != ObjectRef.parse(row['transfer_ref'])):
            raise StateStoreError('Model interruption cannot replace a prior observation or completed response.')
        transfer(view, row)


def record_interruption(store, value, *, clock=time.time):
    if policy(store.view()) is None or value.get('model_request_write_started') is not True:
        return
    ref = store.put_blob('model_transfer', TRANSFER_SCHEMA, canonical_bytes(value))
    row = dict(schema_version=SCHEMA, call_id=value['call_id'], request_ref=value['request_ref'],
               transfer_ref=ref.as_dict(), ended_at=clock())
    store.commit(store.head(), CommitBatch((StateUpdate('model_interruptions', row['call_id'],
        store.put_object('model_interruption', row)), StateUpdate('model_transfers', row['call_id'], ref)),
        reason='model_transfer_interrupted'))


def recover_unknown_dispatch(
    store,
    call_id: str,
    *,
    reason: str,
    expected_state_sha256: str | None = None,
    clock=time.time,
    created_at: str | None = None,
):
    """Explicitly replace one dispatched call whose process ended without a response."""
    from .call_journal import CallOutcomeUnknown, ModelCallJournal

    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Unknown dispatch recovery requires a reason.')
    view = store.view()
    if expected_state_sha256 is not None and view.state_ref.sha256 != expected_state_sha256:
        raise StateStoreError('Run state changed before unknown dispatch recovery.')
    old = view.get('model_calls', call_id)
    if old is None:
        raise StateStoreError('Unknown dispatch recovery requires a captured model call.')
    current = latest_call(view, call_id)
    if current['call_id'] != call_id:
        return current['call_id']
    if old['phase'] != 'dispatched' or old['response_ref'] is not None:
        raise StateStoreError('Unknown dispatch recovery requires one unresolved dispatched call.')
    journal = ModelCallJournal(store)
    if validate_transition not in store._validators.values():
        raise StateStoreError('Replacement calls require their interruption validator.')
    configured = policy(view)
    if configured is None:
        raise CallOutcomeUnknown('Frozen configuration does not authorize model call replacement.')
    if old.get('retry', {}).get('index', 0) >= len(configured['retry_delays_seconds']):
        raise CallOutcomeUnknown('Model replacement allowance is exhausted.')
    from .run_control import control_batch, run_status, validate_model_call_cost
    from .model_budget_state import validate_model_call_budget
    status = run_status(view, fast=True)['status']
    if status not in {'paused', 'running'}:
        raise StateStoreError('Model replacement requires a running or paused run.')
    interruption_ref = view.reference('model_interruptions', call_id)
    if interruption_ref is not None:
        diagnostic = transfer(view, view.read_object(interruption_ref))
        if not retryable(diagnostic):
            raise StateStoreError('Explicit replacement requires an unresolved eligible transfer.')
    # Reuse the preparation gates before any object, event or control write.
    # Shared campaign reservations remain a separate send-time authorization.
    candidate = dict(old, phase='prepared')
    validate_model_call_budget(view, candidate)
    validate_model_call_cost(view, candidate)
    if interruption_ref is None:
        request_ref = ObjectRef.parse(old['request_ref'])
        empty_sha256 = hashlib.sha256(b'').hexdigest()
        value = {
            'call_id': call_id,
            'request_ref': request_ref.as_dict(),
            'status': 'unknown',
            'model_request_write_started': True,
            'phase': 'unknown',
            'http_status': None,
            'errors': [],
            'received_bytes': 0,
            'received_sha256': empty_sha256,
            'partial_response_base64': '',
            'reason': reason.strip(),
            'recorded_at': clock(),
        }
        ref = store.put_blob('model_transfer', TRANSFER_SCHEMA, canonical_bytes(value))
        row = {
            'schema_version': SCHEMA,
            'call_id': call_id,
            'request_ref': request_ref.as_dict(),
            'transfer_ref': ref.as_dict(),
            'ended_at': value['recorded_at'],
        }
        store.commit(
            view.state_ref,
            CommitBatch(
                (
                    StateUpdate('model_interruptions', call_id, store.put_object('model_interruption', row)),
                    StateUpdate('model_transfers', call_id, ref),
                ),
                reason='unknown_model_dispatch_authorized',
            ),
        )
        view = store.view()
    if status == 'paused':
        store.commit(
            view.state_ref,
            control_batch(
                store,
                status='running',
                reason_code='resumed',
                created_at=created_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            ),
        )
    return replacement(journal, call_id, reason=reason)


def active_calls(view):
    """Calls which may supply scientific results; old charges remain in model_calls."""
    rows = [(key, view.read_object(ref)) for key, ref in view.references('model_calls')]
    replaced = {view.read_object(ObjectRef.parse(row['retry']['previous_ref']))['call_id']
                for _, row in rows if row['schema_version'] == CALL_SCHEMA}
    return [(key, row) for key, row in rows if key not in replaced]


def latest_call(view, identifier):
    call = view.get('model_calls', identifier)
    if call is None:
        raise StateStoreError('Model call is not prepared.')
    request = call['request_ref']
    matches = [row for _, row in active_calls(view) if row['request_ref'] == request]
    if len(matches) != 1:
        raise StateStoreError('Captured model operation has ambiguous replacement calls.')
    return matches[0]


def validate_retry(view, value):
    from .call_journal import _call_id
    retry = value['retry']
    authorization = validate_authorization(view.read_object(ObjectRef.parse(retry['authorization_ref'])))
    if (authorization['source_state_ref'] != view.state_ref.as_dict()
            or authorization['previous_ref'] != retry['previous_ref']
            or authorization['replacement_call_id'] != value['call_id']):
        raise StateStoreError('Replacement does not bind its explicit authorization.')
    previous_ref = ObjectRef.parse(retry['previous_ref'])
    previous = view.read_object(previous_ref)
    index = previous.get('retry', {}).get('index', 0) + 1
    configured = policy(view)
    if (configured is None or index > len(configured['retry_delays_seconds'])
            or retry['index'] != index or previous['phase'] != 'dispatched'
            or view.reference('model_calls', previous['call_id']) != previous_ref
            or latest_call(view, previous['call_id']) != previous
            or value['request_ref'] != previous['request_ref']):
        raise StateStoreError('Model replacement differs from its unresolved predecessor or retry allowance.')
    interruption_ref = ObjectRef.parse(retry['interruption_ref'])
    if view.reference('model_interruptions', previous['call_id']) != interruption_ref:
        raise StateStoreError('Model replacement lacks a committed interruption.')
    row = view.read_object(interruption_ref)
    if (not retryable(transfer(view, row))
            or retry['not_before'] != row['ended_at'] + configured['retry_delays_seconds'][index - 1]):
        raise StateStoreError('Model replacement lacks eligible transfer evidence or durable backoff.')
    request = view.read_object(ObjectRef.parse(value['request_ref']))
    expected = _call_id(view.state_ref.run_id, request['operation_id'] + ':transfer-retry:' + str(index))
    if value['call_id'] != expected or value['prepared_state_ref'] != view.state_ref.as_dict():
        raise StateStoreError('Model replacement identity or preparation state differs.')


def replacement(journal, identifier, *, reason):
    from .call_journal import CallOutcomeUnknown, _call_id
    store = journal.store
    if validate_transition not in store._validators.values():
        raise StateStoreError('Replacement calls require their interruption validator.')
    view = store.view()
    old = latest_call(view, identifier)
    configured = policy(view)
    index = old.get('retry', {}).get('index', 0) + 1
    ref = view.reference('model_interruptions', old['call_id'])
    if configured is None or ref is None or index > len(configured['retry_delays_seconds']):
        raise CallOutcomeUnknown('No eligible interruption or remaining model replacement allowance.')
    row = view.read_object(ref)
    if not retryable(transfer(view, row)):
        raise CallOutcomeUnknown('Model interruption is not eligible for explicit replacement.')
    request = view.read_object(ObjectRef.parse(old['request_ref']))
    key = _call_id(store.run_id, request['operation_id'] + ':transfer-retry:' + str(index))
    authorization = store.put_object('model_replacement_authorization', dict(
        schema_version=AUTHORIZATION_SCHEMA, source_state_ref=view.state_ref.as_dict(),
        previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
        replacement_call_id=key, reason=reason))
    value = dict(schema_version=CALL_SCHEMA, call_id=key, prepared_state_ref=view.state_ref.as_dict(),
        request_ref=old['request_ref'], phase='prepared', response_ref=None, usage=None, science_updates=[],
        retry=dict(previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
            interruption_ref=ref.as_dict(), authorization_ref=authorization.as_dict(), index=index,
            not_before=row['ended_at'] + configured['retry_delays_seconds'][index - 1]))
    store.commit(view.state_ref, CommitBatch((
        StateUpdate('model_replacement_authorizations', key, authorization),
        StateUpdate('model_calls', key, store.put_object('model_call', value)),
        StateUpdate('model_requests', key, ObjectRef.parse(old['request_ref']))), reason='model_call_replacement_prepared'))
    return key


def wait_for_call(call, *, clock=time.time, sleep=time.sleep):
    deadline = call.get('retry', {}).get('not_before')
    if call['phase'] == 'prepared' and deadline is not None:
        while clock() < deadline:
            from .cooperative_pause import check_pause
            check_pause()
            sleep(min(1, deadline - clock()))


def recovery_status(view):
    return [dict(call_id=key, phase=call['phase'], retry=call['retry'])
            for key, call in active_calls(view) if call['schema_version'] == CALL_SCHEMA]
