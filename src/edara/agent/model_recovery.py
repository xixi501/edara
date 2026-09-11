"""Bounded replacement of an interrupted model generation, never an experiment."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import time
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateStoreError, StateUpdate, canonical_bytes

POLICY_SCHEMA = 'edara.agent-model-recovery-policy/v1'
SCHEMA = 'edara.agent-model-interruption/v1'
TRANSFER_SCHEMA = 'edara.agent-model-transfer-bytes/v1'
CALL_SCHEMA = 'edara.agent-model-call/v2'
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


CODECS = (ObjectCodec('model_interruption', SCHEMA, validate_interruption),
          ObjectCodec('model_transfer', TRANSFER_SCHEMA, lambda value: value, 'bytes'))


def transfer(view, row):
    value = json.loads(view.read_blob(ObjectRef.parse(row['transfer_ref'])))
    if (value['call_id'] != row['call_id'] or value['request_ref'] != row['request_ref']
            or value['status'] != 'interrupted' or value['model_request_write_started'] is not True):
        raise StateStoreError('Interruption does not bind an ended, dispatched transfer.')
    raw = base64.b64decode(value['partial_response_base64'] or '', validate=True)
    if len(raw) != value['received_bytes'] or hashlib.sha256(raw).hexdigest() != value['received_sha256']:
        raise StateStoreError('Interrupted response bytes differ from their diagnostic.')
    return value


def retryable(value):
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


def replacement(journal, identifier):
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
        raise CallOutcomeUnknown('Model interruption is not eligible for automatic replacement.')
    request = view.read_object(ObjectRef.parse(old['request_ref']))
    key = _call_id(store.run_id, request['operation_id'] + ':transfer-retry:' + str(index))
    value = dict(schema_version=CALL_SCHEMA, call_id=key, prepared_state_ref=view.state_ref.as_dict(),
        request_ref=old['request_ref'], phase='prepared', response_ref=None, usage=None, science_updates=[],
        retry=dict(previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
            interruption_ref=ref.as_dict(), index=index,
            not_before=row['ended_at'] + configured['retry_delays_seconds'][index - 1]))
    store.commit(view.state_ref, CommitBatch((
        StateUpdate('model_calls', key, store.put_object('model_call', value)),
        StateUpdate('model_requests', key, ObjectRef.parse(old['request_ref']))), reason='model_call_replacement_prepared'))
    return key


def wait_for_call(call, *, clock=time.time, sleep=time.sleep):
    deadline = call.get('retry', {}).get('not_before')
    if call['phase'] == 'prepared' and deadline is not None:
        while clock() < deadline:
            sleep(min(1, deadline - clock()))


def recovery_status(view):
    return [dict(call_id=key, phase=call['phase'], retry=call['retry'])
            for key, call in active_calls(view) if call['schema_version'] == CALL_SCHEMA]
