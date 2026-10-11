"""Append-only evidence for a funded campaign's proven unsent reservation."""
from __future__ import annotations

import hashlib
import json

from edara.artifacts import atomic_write_json
from .store_v2 import ObjectRef, StateRef, StateStoreError, _checked_path, digest

AUTHORITY = 'edara.campaign-unsent-settlement-authority/v1'
WITNESS = 'edara.campaign-unsent-settlement/v1'
MUTABLE = {'status', 'error_category', 'response_model', 'prompt_tokens',
           'completion_tokens', 'total_tokens', 'charged_cost_microusd'}
ACTIVE = {'reserved', 'billing_uncertain'}


def _directory(identifier):
    if (not isinstance(identifier, str) or not identifier.startswith('call-')
            or not identifier[5:].isdigit()):
        raise StateStoreError('Settlement reservation identity is invalid.')
    return 'settlements/' + identifier + '/'


def _same_reservation(original, current):
    if (set(original) != set(current)
            or any(original[k] != current[k] for k in set(original) - MUTABLE)
            or current['charged_cost_microusd'] > original['reserved_cost_microusd']):
        raise StateStoreError('Settlement changed the original reservation or its ceiling.')


def _authority(value, binding):
    from .connection_recovery import validate_recovery
    from .call_journal import validate_call
    fields = {'schema_version', 'binding', 'source_state_ref', 'request_binding',
              'model_call', 'connection_recovery', 'original_attempt'}
    if set(value) != fields or value['schema_version'] != AUTHORITY or value['binding'] != binding:
        raise StateStoreError('Unsent settlement authority differs.')
    source = StateRef.parse(value['source_state_ref'])
    call, recovery, request = value['model_call'], value['connection_recovery'], value['request_binding']
    validate_call(call)
    validate_recovery(recovery)
    ref = ObjectRef.parse(call['request_ref'])
    original = value['original_attempt']
    if (source.run_id != ref.run_id or call['phase'] != 'prepared'
            or call['response_ref'] is not None or call['usage'] is not None
            or recovery['call_id'] != request['request_id'] or call['call_id'] != request['request_id']
            or recovery['request_ref'] != call['request_ref']
            or request['request_sha256'] != ref.sha256
            or recovery['reservation_id'] != original['reservation_id']
            or original['status'] != 'billing_uncertain'):
        raise StateStoreError('Settlement authority does not prove the same unsent request.')
    return value


def _append(root, name, value):
    path = _checked_path(root / name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise StateStoreError('Existing settlement evidence cannot be rewritten.')
    else:
        atomic_write_json(path, value)


def authorize(ledger, store, call_id, identifier):
    """Called only after CampaignLedger validates the native request and owner."""
    if ledger.manifest.get('schema_version') != 'edara.acceptance-campaign/v2' or ledger._policy == ledger.manifest['policy']:
        return
    from .campaign_budget import _authority_read
    original = next(a for a in ledger.receipt()['attempts'] if a['reservation_id'] == identifier)
    name = _directory(identifier) + 'authority.json'
    saved = _authority_read(ledger.root, name, optional=True)
    if saved is not None:
        value = _authority(json.loads(saved), ledger.binding)
        if value['request_binding'] != ledger._request:
            raise StateStoreError('Settlement belongs to a different native request.')
        _same_reservation(value['original_attempt'], original)
        return
    if original['status'] != 'billing_uncertain':
        return
    view = store.view()
    value = dict(schema_version=AUTHORITY, binding=ledger.binding,
        source_state_ref=view.state_ref.as_dict(), request_binding=ledger._request,
        model_call=view.get('model_calls', call_id),
        connection_recovery=view.get('connection_recovery', call_id), original_attempt=original)
    _append(ledger.root, name, _authority(value, ledger.binding))


def preserve(ledger, previous, current):
    """Persist evidence before the receipt; a crash leaves only unused evidence."""
    from .campaign_budget import _authority_read
    for old, new in zip(previous['attempts'], current['attempts']):
        if old == new:
            continue
        name = _directory(old['reservation_id'])
        raw = _authority_read(ledger.root, name + 'authority.json', optional=True)
        if raw is None:
            continue
        authority = _authority(json.loads(raw), ledger.binding)
        original = authority['original_attempt']
        if old['status'] not in ACTIVE:
            raise StateStoreError('A completed historical settlement cannot change.')
        _same_reservation(original, old)
        _same_reservation(original, new)
        value = dict(schema_version=WITNESS, authority_sha256=hashlib.sha256(raw).hexdigest(),
                     original_attempt=original, current_attempt=new)
        _append(ledger.root, name + digest(new) + '.json', value)


def verify(root, binding, previous, current, *, authority_reader=None):
    """The sole exception to an amendment's immutable historical attempt prefix."""
    from .campaign_budget import _authority_read
    if previous['status'] not in ACTIVE:
        raise StateStoreError('USD amendment changed a completed historical attempt.')
    name = _directory(previous['reservation_id'])
    raw = _authority_read(root, name + 'authority.json', authority_reader)
    authority = _authority(json.loads(raw), binding)
    original = authority['original_attempt']
    for row in (previous, current):
        _same_reservation(original, row)
        if row == original:
            continue
        value = json.loads(_authority_read(root, name + digest(row) + '.json', authority_reader))
        expected = dict(schema_version=WITNESS, authority_sha256=hashlib.sha256(raw).hexdigest(),
                        original_attempt=original, current_attempt=row)
        if value != expected:
            raise StateStoreError('Historical attempt lacks its exact settlement evidence.')
