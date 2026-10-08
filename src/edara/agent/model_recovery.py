"""Bounded replacement of an interrupted model generation, never an experiment."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import errno
import http.client
import ssl
import urllib.error
import time
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes

POLICY_SCHEMA = 'edara.agent-model-recovery-policy/v1'
POLICY_SCHEMA_V2 = 'edara.agent-model-recovery-policy/v2'
GRANT_SCHEMA = 'edara.agent-model-recovery-grant/v1'
GRANT_SCHEMA_V2 = 'edara.agent-model-recovery-grant/v2'
HANDOFF_SCHEMA = 'edara.agent-model-recovery-handoff/v2'
DETACHED_HANDOFF_SCHEMA = 'edara.agent-model-recovery-handoff/v3'
SCHEMA = 'edara.agent-model-interruption/v1'
TRANSFER_SCHEMA = 'edara.agent-model-transfer-bytes/v1'
CALL_SCHEMA = 'edara.agent-model-call/v2'
AUTHORIZATION_SCHEMA = 'edara.agent-model-replacement-authorization/v1'
DEFAULT_POLICY = dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[5, 30])
AUTOMATIC_POLICY = dict(schema_version=POLICY_SCHEMA_V2, retry_delays_seconds=[5, 30])


def validate_policy(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'retry_delays_seconds'}
            or value['schema_version'] not in {POLICY_SCHEMA, POLICY_SCHEMA_V2}
            or not isinstance(value['retry_delays_seconds'], list)
            or not 1 <= len(value['retry_delays_seconds']) <= 3
            or any(type(n) is not int or not 1 <= n <= 300 for n in value['retry_delays_seconds'])):
        raise StateStoreError('Model recovery requires explicit bounded retry delays.')
    if value['schema_version'] == POLICY_SCHEMA_V2 and value['retry_delays_seconds'] != [5, 30]:
        raise StateStoreError('Automatic recovery permits exactly two replacements at 5 and 30 seconds.')
    return value


def policy(view):
    from .task_state import read_task_root
    from .stage_checkpoints import execution_scope
    grant_ref = view.reference('model_recovery', execution_scope(view))
    if grant_ref is not None:
        grant = _read_grant(view, grant_ref)
        if grant['scope_id'] != execution_scope(view):
            raise StateStoreError('Recovery authorization belongs to another execution branch.')
        return grant['policy']
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    value = config.get('model_call_recovery')
    return None if value is None else validate_policy(value)


def _read_grant(view, ref):
    from .task_state import CAPSULE_SCHEMA, read_task_root
    if ref.kind != 'run_capsule' or ref.object_schema != CAPSULE_SCHEMA:
        raise StateStoreError('Recovery authorization requires a native run capsule.')
    row = json.loads(view.read_blob(ref))
    fields = {'schema_version', 'scope_id', 'source_state_ref', 'policy', 'reason', 'created_at', 'inherited_from', 'config_ref'}
    if (not isinstance(row, dict) or set(row) != fields or row['schema_version'] not in {GRANT_SCHEMA, GRANT_SCHEMA_V2}
            or not isinstance(row['scope_id'], str) or not row['scope_id']
            or not isinstance(row['reason'], str) or not row['reason'].strip()
            or not isinstance(row['created_at'], str) or not row['created_at'].strip()
            or validate_policy(row['policy']) != AUTOMATIC_POLICY):
        raise StateStoreError('Recovery authorization fields differ.')
    StateRef.parse(row['source_state_ref'])
    if row['config_ref'] != read_task_root(view)['config_capsule']:
        raise StateStoreError('Recovery authorization differs from its frozen configuration.')
    if row['inherited_from'] is not None and not isinstance(row['inherited_from'], dict):
        raise StateStoreError('Inherited recovery authorization lacks its source.')
    return row


def continuation_snapshot(view, *, compact=False):
    """Bind an effective automatic policy and its original authority for handoff."""
    from .stage_checkpoints import execution_scope
    from .task_state import read_task_root
    configured = policy(view)
    if configured is None or configured['schema_version'] != POLICY_SCHEMA_V2:
        return None
    ref = view.reference('model_recovery', execution_scope(view))
    if compact:
        kind = 'grant' if ref is not None else 'frozen_config'
        ref = ref or ObjectRef.parse(read_task_root(view)['config_capsule'])
        return dict(schema_version=DETACHED_HANDOFF_SCHEMA if compact == 'detached' else HANDOFF_SCHEMA, policy=configured,
                    source_scope=execution_scope(view), authority_kind=kind, authority_ref=ref.as_dict())
    if ref is None:
        ref = ObjectRef.parse(read_task_root(view)['config_capsule'])
        authority = json.loads(view.read_blob(ref))
        kind = 'frozen_config'
    else:
        authority = _read_grant(view, ref)
        kind = 'grant'
    return dict(policy=configured, source_scope=execution_scope(view), authority_kind=kind,
                authority_ref=ref.as_dict(), authority=authority,
                authority_base64=base64.b64encode(view.read_blob(ref)).decode('ascii'))


def _validate_snapshot(snapshot, *, run_id, view=None):
    from .task_state import CAPSULE_SCHEMA
    if isinstance(snapshot, dict) and snapshot.get('schema_version') == DETACHED_HANDOFF_SCHEMA:
        if view is None or set(snapshot) != {'schema_version', 'policy', 'source_scope', 'authority_kind', 'authority_ref'}:
            raise StateStoreError('Referenced recovery authority is incomplete.')
        ref = ObjectRef.parse(snapshot['authority_ref'])
        if ref.run_id != run_id or ref.kind != 'run_capsule' or ref.object_schema != CAPSULE_SCHEMA:
            raise StateStoreError('Referenced recovery authority belongs to another run.')
        authority = json.loads(view.read_blob(ref))
        if snapshot['authority_kind'] == 'grant':
            valid = (authority.get('schema_version') in {GRANT_SCHEMA, GRANT_SCHEMA_V2}
                     and authority.get('scope_id') == snapshot['source_scope']
                     and authority.get('policy') == snapshot['policy'])
        else:
            valid = snapshot['authority_kind'] == 'frozen_config' and authority.get('model_call_recovery') == snapshot['policy']
        if not valid or snapshot['policy'] != AUTOMATIC_POLICY:
            raise StateStoreError('Referenced recovery authority differs from the saved policy.')
        return ref
    if isinstance(snapshot, dict) and snapshot.get('schema_version') == HANDOFF_SCHEMA:
        if view is None or view.state_ref.run_id != run_id:
            raise StateStoreError('Referenced recovery handoff requires its retained source view.')
        if snapshot != continuation_snapshot(view, compact=True):
            raise StateStoreError('Referenced recovery handoff differs from its active source authority.')
        return ObjectRef.parse(snapshot['authority_ref'])
    if (not isinstance(snapshot, dict) or set(snapshot) != {
            'policy', 'source_scope', 'authority_kind', 'authority_ref', 'authority', 'authority_base64'}
            or snapshot['policy'] != AUTOMATIC_POLICY
            or not isinstance(snapshot['source_scope'], str) or not snapshot['source_scope']):
        raise StateStoreError('Recovery handoff snapshot differs.')
    ref = ObjectRef.parse(snapshot['authority_ref'])
    try:
        raw = base64.b64decode(snapshot['authority_base64'], validate=True)
        same_body = json.loads(raw) == snapshot['authority']
    except (ValueError, TypeError, UnicodeError) as error:
        raise StateStoreError('Recovery handoff authority bytes are invalid.') from error
    if (not same_body or ref.run_id != run_id or ref.kind != 'run_capsule' or ref.object_schema != CAPSULE_SCHEMA
            or hashlib.sha256(raw).hexdigest() != ref.sha256):
        raise StateStoreError('Recovery handoff authority bytes differ.')
    body = snapshot['authority']
    if snapshot['authority_kind'] == 'grant':
        if (body.get('schema_version') not in {GRANT_SCHEMA, GRANT_SCHEMA_V2} or body.get('policy') != AUTOMATIC_POLICY
                or body.get('scope_id') != snapshot['source_scope']):
            raise StateStoreError('Recovery handoff grant differs.')
    elif snapshot['authority_kind'] == 'frozen_config':
        if body.get('model_call_recovery') != AUTOMATIC_POLICY:
            raise StateStoreError('Recovery handoff frozen policy differs.')
    else:
        raise StateStoreError('Recovery handoff authority kind differs.')
    return ref


def prepare_inherited_grant(store, *, snapshot, branch_id, source_head, created_at):
    """Return a grant update for the same commit as its checkpoint continuation."""
    if snapshot is None:
        return None
    from .task_state import CAPSULE_SCHEMA, read_task_root
    compact = snapshot.get('schema_version') in {HANDOFF_SCHEMA, DETACHED_HANDOFF_SCHEMA}
    _validate_snapshot(snapshot, run_id=store.run_id, view=store.view(staged_refs=(ObjectRef.parse(snapshot['authority_ref']),)) if compact else None)
    source = StateRef.parse(source_head)
    if source.run_id != store.run_id:
        raise StateStoreError('Recovery handoff belongs to another research run.')
    # A grant may have been made after the retained checkpoint. Preserve its
    # original bytes as well as the explicit continuation provenance.
    if compact:
        if snapshot.get('schema_version') == HANDOFF_SCHEMA and source != store.head():
            raise StateStoreError('Referenced recovery handoff requires the complete source prefix.')
    else:
        copied = store.put_blob('run_capsule', CAPSULE_SCHEMA, base64.b64decode(snapshot['authority_base64'], validate=True))
        if copied.as_dict() != snapshot['authority_ref']:
            raise StateStoreError('Recovery handoff cannot rebind its authority.')
    body = dict(schema_version=GRANT_SCHEMA_V2 if compact else GRANT_SCHEMA, scope_id=branch_id,
                source_state_ref=store.head().as_dict(), policy=dict(AUTOMATIC_POLICY),
                config_ref=read_task_root(store.view())['config_capsule'],
                reason='Inherited explicit automatic recovery authorization.', created_at=created_at,
                inherited_from=dict(source_head=source_head, snapshot=snapshot))
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
    return StateUpdate('model_recovery', branch_id, ref)


def _validate_grant_updates(view, batch):
    from .stage_checkpoints import execution_scope
    for update in batch.updates:
        if update.collection != 'model_recovery':
            continue
        row = _read_grant(view, update.value)
        if (view.reference('model_recovery', update.key) is not None
                or row['scope_id'] != update.key or row['source_state_ref'] != view.state_ref.as_dict()):
            raise StateStoreError('Recovery authorization cannot overwrite or rebind history.')
        inherited = row['inherited_from']
        if inherited is None:
            if row['schema_version'] == GRANT_SCHEMA_V2:
                raise StateStoreError('Referenced recovery grant requires its inherited source.')
            control = view.get('run_control', 'current')
            if (control is None or control['status'] != 'paused' or update.key != execution_scope(view)
                    or len(batch.updates) != 1):
                raise StateStoreError('Enabling automatic recovery requires one paused branch authorization.')
        else:
            if set(inherited) != {'source_head', 'snapshot'}:
                raise StateStoreError('Inherited recovery authority fields differ.')
            compact = inherited['snapshot'].get('schema_version') in {HANDOFF_SCHEMA, DETACHED_HANDOFF_SCHEMA}
            if (row['schema_version'] == GRANT_SCHEMA_V2) != compact:
                raise StateStoreError('Recovery grant and handoff versions differ.')
            _validate_snapshot(inherited['snapshot'], run_id=view.state_ref.run_id, view=view if compact else None)
            if inherited['snapshot'].get('schema_version') == HANDOFF_SCHEMA and inherited['source_head'] != view.state_ref.as_dict():
                raise StateStoreError('Referenced recovery handoff source head differs.')
            continuations = [json.loads(view.read_blob(u.value)) for u in batch.updates
                             if u.collection == 'checkpoint_continuations' and u.key == update.key]
            if (len(continuations) != 1 or continuations[0]['source_head'] != inherited['source_head']
                    or continuations[0].get('inherited_controls', {}).get('model_recovery') != inherited['snapshot']):
                raise StateStoreError('Inherited recovery requires its bound checkpoint continuation.')


def enable_recovery(store, *, reason, expected_state_sha256=None, expected_state_ref=None, created_at=None):
    """Explicitly authorize v2 on a paused branch; never resume or alter config."""
    from datetime import datetime, timezone
    from .stage_checkpoints import execution_scope
    from .task_state import CAPSULE_SCHEMA, read_task_root
    view = store.view()
    if (expected_state_sha256 is not None and expected_state_sha256 != view.state_ref.sha256
            or expected_state_ref is not None and StateRef.parse(expected_state_ref) != view.state_ref):
        raise StateStoreError('Run state changed before enabling automatic recovery.')
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Automatic recovery requires an explicit authorization reason.')
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'paused':
        raise StateStoreError('Automatic recovery can only be enabled on a paused run.')
    if validate_transition not in store._validators.values():
        raise StateStoreError('Automatic recovery requires its transition validator.')
    existing = continuation_snapshot(view)
    if existing is None:
        body = dict(schema_version=GRANT_SCHEMA, scope_id=execution_scope(view),
                    source_state_ref=view.state_ref.as_dict(), policy=dict(AUTOMATIC_POLICY), reason=reason.strip(),
                    config_ref=read_task_root(view)['config_capsule'],
                    created_at=created_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                    inherited_from=None)
        ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
        store.commit(view.state_ref, CommitBatch((StateUpdate('model_recovery', body['scope_id'], ref),),
                                                reason='automatic_model_recovery_enabled'))
    return dict(status='enabled', policy=policy(store.view()), state_ref=store.head().as_dict(), automatic_dispatch=False)


def is_recovery_error(error):
    """Recognize current transport failures without hiding storage/validation errors."""
    from edara.errors import LLMError
    network_types = (ConnectionError, TimeoutError, http.client.HTTPException,
                     urllib.error.URLError, ssl.SSLError)
    network_numbers = {errno.ECONNABORTED, errno.ECONNREFUSED, errno.ECONNRESET, errno.EHOSTUNREACH,
                       errno.ENETDOWN, errno.ENETRESET, errno.ENETUNREACH, errno.EPIPE, errno.ETIMEDOUT,
                       10050, 10051, 10052, 10053, 10054, 10060, 10061, 10064, 10065}
    if not isinstance(error, (LLMError, *network_types, OSError)):
        return False
    found, current, seen = False, error, set()
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, StateStoreError):
            return False
        if isinstance(current, OSError) and not isinstance(current, network_types):
            if type(current).__name__ != 'ProviderStreamError' and current.errno not in network_numbers:
                return False
        found = found or isinstance(current, network_types) or type(current).__name__ == 'ProviderStreamError'
        found = found or isinstance(current, OSError) and current.errno in network_numbers
        current = current.__cause__ or getattr(current, 'reason', None)
    return found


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


def _validate_transfer(value, *, call_id, request_ref):
    if (not isinstance(value, dict) or value.get('call_id') != call_id or value.get('request_ref') != request_ref
            or value.get('status') not in {'interrupted', 'unknown'}
            or value.get('model_request_write_started') is not True):
        raise StateStoreError('Interruption does not bind an ended, dispatched transfer.')
    try:
        raw = base64.b64decode(value['partial_response_base64'] or '', validate=True)
        valid = len(raw) == value['received_bytes'] and hashlib.sha256(raw).hexdigest() == value['received_sha256']
    except (ValueError, TypeError, KeyError) as error:
        raise StateStoreError('Interrupted response bytes are invalid.') from error
    if not valid:
        raise StateStoreError('Interrupted response bytes differ from their diagnostic.')
    if value['status'] == 'unknown':
        if (value.get('phase') != 'unknown' or value.get('errors') != []
                or not isinstance(value.get('reason'), str) or not value['reason'].strip()):
            raise StateStoreError('Unknown dispatch recovery requires an explicit reason.')
    return value


def transfer(view, row):
    value = json.loads(view.read_blob(ObjectRef.parse(row['transfer_ref'])))
    return _validate_transfer(value, call_id=row['call_id'], request_ref=row['request_ref'])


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
    _validate_grant_updates(view, batch)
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
    _record_interruption(store, value, ended_at=clock())


def _record_interruption(store, value, *, ended_at):
    ref = store.put_blob('model_transfer', TRANSFER_SCHEMA, canonical_bytes(value))
    row = dict(schema_version=SCHEMA, call_id=value['call_id'], request_ref=value['request_ref'],
               transfer_ref=ref.as_dict(), ended_at=ended_at)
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
    from .work_continuation import recovery_delay
    if recovery_delay(view, old, old.get('retry', {}).get('index', 0) + 1) is None:
        raise CallOutcomeUnknown('Model replacement allowance is exhausted.')
    from .run_control import run_status
    status = run_status(view, fast=True)['status']
    if status not in {'paused', 'running'}:
        raise StateStoreError('Model replacement requires a running or paused run.')
    diagnostic, ended_at, classification = _diagnostic(store, old, reason=reason, clock=clock)
    if classification != 'eligible':
        raise StateStoreError('Explicit replacement requires an unresolved eligible transfer: ' + classification)
    _preflight_replacement(view, old)
    if view.reference('model_interruptions', call_id) is None:
        _record_interruption(store, diagnostic, ended_at=ended_at)
    # Preparing a replacement is not an instruction to resume a paused run.
    return replacement(journal, call_id, reason=reason)


def _preflight_replacement(view, call):
    from .run_control import validate_model_call_cost
    from .model_budget_state import validate_model_call_budget
    candidate = dict(call, phase='prepared')
    validate_model_call_budget(view, candidate)
    validate_model_call_cost(view, candidate)


def _bound_side_file(path, call):
    from .store_v2 import _checked_path
    path = _checked_path(path)
    try:
        value = json.loads(path.read_bytes())
    except (ValueError, UnicodeError) as error:
        raise StateStoreError('Model diagnostic side file is invalid.') from error
    if (not isinstance(value, dict) or value.get('call_id') != call['call_id']
            or value.get('request_ref') != call['request_ref']):
        raise StateStoreError('Model diagnostic side file belongs to another request.')
    return value


def _diagnostic(store, call, *, reason, clock):
    """Recover only bound transfer facts; a rejection must never become unknown."""
    view = store.view()
    provider_path = store.run_dir / 'control' / 'provider_errors' / (call['call_id'] + '.json')
    if provider_path.exists():
        value = _bound_side_file(provider_path, call)
        return value, None, 'provider_rejection'
    ref = view.reference('model_interruptions', call['call_id'])
    if ref is not None:
        row = view.read_object(ref)
        value = transfer(view, row)
        return value, row['ended_at'], 'eligible' if retryable(value) else 'ineligible_transfer'
    folder = store.run_dir / 'control' / 'model_transfers'
    eligible = []
    for path in sorted(folder.glob(call['call_id'] + '*.json')):
        # Older native releases used one file; new releases bind a connection.
        tail = path.name[len(call['call_id']):]
        if tail != '.json' and not (tail.startswith('-connection-') and tail[12:-5].isdigit()):
            continue
        value = _bound_side_file(path, call)
        if value.get('model_request_write_started') is False:
            continue  # A recorded, definitely unsent connection is not this dispatch.
        if value.get('status') == 'complete':
            return value, None, 'completed_transfer_without_response'
        # Validate original bytes even for non-retryable diagnostics. The
        # temporary flag only admits legacy metadata to byte validation; it is
        # never stored or used as evidence that a request was sent.
        _validate_transfer(dict(value, model_request_write_started=True),
                           call_id=call['call_id'], request_ref=call['request_ref'])
        errors = value.get('errors', [])
        if (value.get('http_status') not in (None, 200)
                or isinstance(errors, list) and any(isinstance(e, dict) and e.get('type') == 'HTTPError' for e in errors)):
            return value, None, 'ineligible_transfer'
        if value.get('model_request_write_started') is not True:
            # Older side files may not describe the write boundary. Existing
            # evidence must not be discarded to invent an unknown outcome.
            return value, None, 'unconfirmed_transfer_boundary'
        if not retryable(value):
            return value, None, 'ineligible_transfer'
        eligible.append((value, min(clock(), path.stat().st_mtime)))
    if len(eligible) > 1:
        raise StateStoreError('Dispatched call has ambiguous transfer diagnostics.')
    if eligible:
        return *eligible[0], 'eligible'
    value = dict(call_id=call['call_id'], request_ref=call['request_ref'], status='unknown',
                 model_request_write_started=True, phase='unknown', http_status=None, errors=[],
                 received_bytes=0, received_sha256=hashlib.sha256(b'').hexdigest(),
                 partial_response_base64='', reason=reason.strip(), recorded_at=clock())
    return value, value['recorded_at'], 'eligible'


def _failure_pause(call, diagnostic, classification):
    errors = diagnostic.get('errors', [])
    rejected = (classification == 'provider_rejection'
                or diagnostic.get('http_status') not in (None, 200)
                or any(isinstance(error, dict) and error.get('type') == 'HTTPError' for error in errors))
    if rejected:
        reason, error_type = 'model_provider_rejected', 'HTTPError'
    elif classification == 'completed_transfer_without_response':
        reason, error_type = 'model_response_not_persisted', 'ResponseNotPersisted'
    elif classification == 'unconfirmed_transfer_boundary':
        reason, error_type = 'model_transfer_diagnostic_incomplete', 'TransferDiagnosticIncomplete'
    else:
        reason = 'model_transfer_not_recoverable'
        error_type = errors[0].get('type') if errors and isinstance(errors[0], dict) else None
        error_type = error_type or 'NonRecoverableModelTransfer'
    # The native pause preserves the complete original JSON. Do not fabricate
    # a successful response or change its unknown billing reservation.
    message = canonical_bytes(dict(call_id=call['call_id'], classification=classification,
                                   original_diagnostic=diagnostic)).decode('utf-8')
    return dict(pause_reason=reason, diagnostic=dict(error_type=error_type, message=message))


def auto_prepare(store, call_id, *, clock=time.time):
    """Prepare at most one authorized replacement, without sending or resuming."""
    from .call_journal import ModelCallJournal
    view = store.view()
    call = latest_call(view, call_id)
    base = dict(call_id=call['call_id'], replacement_index=call.get('retry', {}).get('index', 0))
    if call['phase'] in {'received', 'committed'}:
        return dict(base, status='saved', reason='persisted_response')
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'running':
        return dict(base, status='paused', reason='run_not_running')
    if call['phase'] == 'prepared':
        return dict(base, status='prepared', reason='existing_request')
    # Diagnostic truth does not depend on permission to generate a replacement.
    # Legacy/manual runs must also preserve known failures instead of calling
    # an HTTP rejection or a completed transfer an unknown provider outcome.
    diagnostic, ended_at, classification = _diagnostic(store, call,
        reason='Captured research request has no persisted provider response after process interruption.', clock=clock)
    if classification != 'eligible':
        return dict(base, status='ineligible', reason=classification,
                    **_failure_pause(call, diagnostic, classification))
    configured = policy(view)
    if configured is None or configured['schema_version'] != POLICY_SCHEMA_V2:
        return dict(base, status='disabled', reason='automatic_recovery_not_authorized')
    if validate_transition not in store._validators.values():
        raise StateStoreError('Automatic recovery requires its transition validator.')
    from .work_continuation import recovery_delay
    if recovery_delay(view, call, base['replacement_index'] + 1) is None:
        return dict(base, status='exhausted', reason='model_recovery_exhausted')
    from .cooperative_pause import check_pause
    check_pause()
    _preflight_replacement(view, call)
    if view.reference('model_interruptions', call['call_id']) is None:
        _record_interruption(store, diagnostic, ended_at=ended_at)
    key = replacement(ModelCallJournal(store), call['call_id'],
                      reason='Automatic recovery authorized by model recovery policy v2.')
    return dict(status='prepared', call_id=key, replacement_index=base['replacement_index'] + 1,
                reason='automatic_replacement_prepared')


def active_calls(view):
    """Calls which may supply scientific results; old charges remain in model_calls."""
    rows = [(key, view.read_object(ref)) for key, ref in view.references('model_calls')]
    replaced = {view.read_object(ObjectRef.parse(row['retry']['previous_ref']))['call_id']
                for _, row in rows if row['schema_version'] == CALL_SCHEMA}
    from .engineering_repair import superseded_call_ids
    from .evaluation_closure import excluded_calls
    from .review_handoff import excluded_calls as closed_reviews
    from .review_trial_closure import excluded_calls as closed_trials
    from .method_document_recovery import excluded_calls as closed_method_requests
    excluded = replaced | superseded_call_ids(view) | excluded_calls(view) | closed_reviews(view) | closed_trials(view) | closed_method_requests(view)
    return [(key, row) for key, row in rows if key not in excluded]


def latest_call(view, identifier):
    call = view.get('model_calls', identifier)
    if call is None:
        raise StateStoreError('Model call is not prepared.')
    matches = []
    for _, row in active_calls(view):
        ancestor = row
        while ancestor['call_id'] != identifier and 'retry' in ancestor:
            ancestor = view.read_object(ObjectRef.parse(ancestor['retry']['previous_ref']))
        if ancestor['call_id'] == identifier:
            matches.append(row)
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
    from .work_continuation import recovery_delay, replacement_request
    delay = recovery_delay(view, previous, index)
    if (configured is None or delay is None
            or retry['index'] != index or previous['phase'] != 'dispatched'
            or view.reference('model_calls', previous['call_id']) != previous_ref
            or latest_call(view, previous['call_id']) != previous
            or value['request_ref'] != replacement_request(view, previous, index)[0]):
        raise StateStoreError('Model replacement differs from its unresolved predecessor or retry allowance.')
    interruption_ref = ObjectRef.parse(retry['interruption_ref'])
    if view.reference('model_interruptions', previous['call_id']) != interruption_ref:
        raise StateStoreError('Model replacement lacks a committed interruption.')
    row = view.read_object(interruption_ref)
    if (not retryable(transfer(view, row))
            or retry['not_before'] != row['ended_at'] + delay):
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
    from .work_continuation import recovery_delay
    delay = recovery_delay(view, old, index)
    if configured is None or ref is None or delay is None:
        raise CallOutcomeUnknown('No eligible interruption or remaining model replacement allowance.')
    row = view.read_object(ref)
    if not retryable(transfer(view, row)):
        raise CallOutcomeUnknown('Model interruption is not eligible for explicit replacement.')
    from .work_continuation import replacement_request
    request_ref, request = replacement_request(view, old, index)
    key = _call_id(store.run_id, request['operation_id'] + ':transfer-retry:' + str(index))
    authorization = store.put_object('model_replacement_authorization', dict(
        schema_version=AUTHORIZATION_SCHEMA, source_state_ref=view.state_ref.as_dict(),
        previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
        replacement_call_id=key, reason=reason))
    value = dict(schema_version=CALL_SCHEMA, call_id=key, prepared_state_ref=view.state_ref.as_dict(),
        request_ref=request_ref, phase='prepared', response_ref=None, usage=None, science_updates=[],
        retry=dict(previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
            interruption_ref=ref.as_dict(), authorization_ref=authorization.as_dict(), index=index,
            not_before=row['ended_at'] + delay))
    store.commit(view.state_ref, CommitBatch((
        StateUpdate('model_replacement_authorizations', key, authorization),
        StateUpdate('model_calls', key, store.put_object('model_call', value)),
        StateUpdate('model_requests', key, ObjectRef.parse(request_ref))), reason='model_call_replacement_prepared'))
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



def delivery_status(view):
    """Derive delivery facts from durable records, including replaced attempts.

    A dispatch is the persisted write boundary, not proof of provider receipt.
    Reading a saved response has no durable counter and must remain unknown.
    """
    calls = [view.read_object(ref) for _, ref in view.references('model_calls')]
    return dict(
        connection_attempts=sum(view.read_object(ref)['attempts']
                                for _, ref in view.references('connection_recovery')),
        prepared_requests=sum(call['phase'] == 'prepared' for call in calls),
        recorded_model_dispatches=sum(call['phase'] != 'prepared' for call in calls),
        unresolved_model_dispatches=sum(call['phase'] == 'dispatched' for call in calls),
        replacement_requests=sum('retry' in call for call in calls),
        replacement_dispatches=sum('retry' in call and call['phase'] != 'prepared' for call in calls),
        saved_responses=sum(call['phase'] in {'received', 'committed'} for call in calls),
        saved_responses_pending_consumption=sum(call['phase'] == 'received' for call in calls),
        committed_output_reuses=len(view.references('output_reuses')),
        same_call_response_replays='unknown')
