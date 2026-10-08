"""Durable operator commands consumed at the native single-writer boundary."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid

from .store_v2 import CommitBatch, ObjectCodec, StateRef, StateStoreError, digest, _checked_path
from . import resources

COMMAND = 'edara.operator-command/v1'
RECEIPT = 'edara.operator-receipt/v1'
OPERATIONS = {'resource.import', 'resource.grant', 'resource.revoke', 'resource.probe', 'request.respond'}


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_command(value):
    resources.exact(value, {'schema_version', 'command_id', 'run_id', 'source_state_ref',
                           'operation', 'payload', 'expected_refs', 'created_at', 'origin'}, 'operator command')
    if (value['schema_version'] != COMMAND or value['origin'] != 'operator'
            or value['operation'] not in OPERATIONS or not isinstance(value['payload'], dict)
            or not isinstance(value['expected_refs'], dict)):
        raise StateStoreError('Invalid operator command.')
    resources.string(value['command_id'], 'command_id')
    ref = StateRef.parse(value['source_state_ref'])
    if value['run_id'] != ref.run_id:
        raise StateStoreError('Operator command has another run.')
    for name, sha in value['expected_refs'].items():
        if name.split('/', 1)[0] not in resources.COLLECTIONS or len(sha) != 64:
            raise StateStoreError('Command expected reference is invalid.')
    return value


def validate_receipt(value):
    resources.exact(value, {'schema_version', 'command', 'command_sha256', 'status', 'reason',
                           'effects', 'source_state_ref'}, 'operator receipt')
    validate_command(value['command'])
    StateRef.parse(value['source_state_ref'])
    if (value['schema_version'] != RECEIPT or value['command_sha256'] != digest(value['command'])
            or value['status'] not in {'applied', 'rejected'} or not isinstance(value['effects'], list)):
        raise StateStoreError('Invalid operator receipt.')
    if value['status'] == 'rejected' and value['effects']:
        raise StateStoreError('Rejected command cannot change resources.')
    for effect in value['effects']:
        resources.exact(effect, {'collection', 'payload'}, 'operator effect')
        resources.VALIDATE[effect['collection']](effect['payload'])
    return value


CODEC = ObjectCodec('operator_receipt', RECEIPT, validate_receipt, 'artifact_json')


def command(view, operation, payload, *, expected_refs=None, command_id=None):
    return validate_command(dict(schema_version=COMMAND, command_id=command_id or uuid.uuid4().hex,
        run_id=view.state_ref.run_id, source_state_ref=view.state_ref.as_dict(),
        operation=operation, payload=deepcopy(payload), expected_refs=expected_refs or {},
        created_at=now(), origin='operator'))


def submit(run_dir, value):
    """Publish one immutable file; duplicate ID cannot replace different content."""
    value = validate_command(value)
    root = _checked_path(Path(run_dir) / 'control' / 'operator-inbox')
    root.mkdir(parents=True, exist_ok=True)
    path = _checked_path(root / (digest(value['command_id']) + '.json'))
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if path.exists():
        if path.read_bytes() != raw:
            raise StateStoreError('Command ID already has different content.')
        return path
    temp = _checked_path(root / (uuid.uuid4().hex + '.pending'))
    try:
        with temp.open('xb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise StateStoreError('Concurrent command ID has different content.') from None
    finally:
        temp.unlink(missing_ok=True)
    return path


def _check_source(view, value):
    source = StateRef.parse(value['source_state_ref'])
    if (source.run_id != view.state_ref.run_id or source.sequence > view.state_ref.sequence
            or view.state_ref_at(source.sequence) != source):
        raise StateStoreError('Operator command source is not this run history.')
    for name, sha in value['expected_refs'].items():
        group, key = name.split('/', 1)
        ref = view.reference(group, key)
        if ref is None or ref.sha256 != sha:
            raise StateStoreError('The affected resource/request version changed: ' + name)


def _effects(view, value, *, probe_result=None):
    _check_source(view, value)
    p, op = value['payload'], value['operation']
    result = []
    def add(group, payload):
        result.append(dict(collection=group, payload=payload))
    if op == 'resource.import':
        profile = resources.validate_profile(p)
        for d in profile['resources']:
            ref = view.reference('resources', d['resource_id'])
            if ref is not None and 'resources/' + d['resource_id'] not in value['expected_refs']:
                raise StateStoreError('Updating a declaration needs its expected version.')
            add('resources', d)
    elif op in {'resource.grant', 'resource.revoke'}:
        if op == 'resource.grant':
            g = resources.grant(p)
        else:
            resources.exact(p, {'resource_id'}, 'revoke')
            g = resources.get(view, 'resource_grants', p['resource_id'])
            if g is None:
                raise StateStoreError('Unknown grant.')
            g = dict(g, revoked=True)
        key = g['resource_id']
        ref = view.reference('resources', key)
        if (ref is None or g['declaration_sha256'] != ref.sha256
                or value['expected_refs'].get('resources/' + key) != ref.sha256):
            raise StateStoreError('Grant requires its current declared resource.')
        old = view.reference('resource_grants', key)
        if old is not None and value['expected_refs'].get('resource_grants/' + key) != old.sha256:
            raise StateStoreError('Grant replacement requires its current version.')
        add('resource_grants', g)
    elif op == 'resource.probe':
        resources.exact(p, {'resource_id'}, 'probe')
        key = p['resource_id']
        ref = view.reference('resources', key)
        if ref is None or value['expected_refs'].get('resources/' + key) != ref.sha256:
            raise StateStoreError('Probe declaration is stale.')
        if not resources.permitted(view, key, 'read', require_verified=False):
            raise StateStoreError('Probe has no read grant.')
        from .resource_probe import probe
        v = (probe(view, key, checked_at=now()) if probe_result is None else probe_result)
        resources.verification(v)
        if v['resource_id'] != key or v['declaration_sha256'] != ref.sha256:
            raise StateStoreError('Probe result source mismatch.')
        add('resource_verifications', v)
    else:
        resources.exact(p, {'request_id', 'action', 'message', 'resource_ids'}, 'request response')
        key = p['request_id']
        old = resources.get(view, 'resource_requests', key)
        ref = view.reference('resource_requests', key)
        if old is None or value['expected_refs'].get('resource_requests/' + key) != ref.sha256:
            raise StateStoreError('Request response needs the current request version.')
        if old['status'] in {'fulfilled', 'withdrawn', 'superseded'}:
            raise StateStoreError('Request no longer accepts responses.')
        if p['action'] not in {'provide', 'partial', 'decline', 'defer', 'withdraw'}:
            raise StateStoreError('Unknown resource response action.')
        resources.string(p['message'], 'response.message')
        resources.strings(p['resource_ids'], None, 'response.resource_ids')
        if any(resources.get(view, 'resources', rid) is None for rid in p['resource_ids']):
            raise StateStoreError('Declare provided resources before referring to them.')
        status = {'provide': 'answered', 'partial': 'answered', 'decline': 'declined',
                  'defer': 'deferred', 'withdraw': 'withdrawn'}[p['action']]
        bound = {}
        for rid in p['resource_ids']:
            for collection in ('resources', 'resource_grants', 'resource_verifications'):
                resource_ref = view.reference(collection, rid)
                if resource_ref is None:
                    continue
                key_path = collection + '/' + rid
                if value['expected_refs'].get(key_path) != resource_ref.sha256:
                    raise StateStoreError('Response must bind the provided resource version: ' + key_path)
                bound[key_path] = resource_ref.as_dict()
        answer = dict(p, command_id=value['command_id'], resource_refs=bound,
                      request_ref=ref.as_dict())
        add('resource_requests', dict(old, status=status, answers=[*old['answers'], answer]))
    return result


def consume_one(store, value):
    value = validate_command(value)
    view = store.view()
    prior = view.get('operator_receipts', value['command_id'])
    if prior is not None:
        if prior['command_sha256'] != digest(value):
            raise StateStoreError('Command ID already committed with different content.')
        return prior
    try:
        effects = _effects(view, value)
        status, reason = 'applied', None
    except StateStoreError as error:
        effects, status, reason = [], 'rejected', str(error)
    receipt = dict(schema_version=RECEIPT, command=value, command_sha256=digest(value),
                   status=status, reason=reason, effects=effects, source_state_ref=view.state_ref.as_dict())
    ref = store.put_object('operator_receipt', receipt)
    from .store_v2 import StateUpdate
    updates = [StateUpdate('operator_receipts', value['command_id'], ref)]
    updates += [resources.update(store, effect['collection'], effect['payload'],
                                 command_id=value['command_id']) for effect in effects]
    store.commit(view.state_ref, CommitBatch(tuple(updates), audit_refs=(ref,), reason='operator_command'))
    return receipt


def consume_pending(store):
    root = _checked_path(store.run_dir / 'control' / 'operator-inbox')
    if not root.exists():
        return []
    result = []
    for path in sorted(root.glob('*.json')):
        value = json.loads(_checked_path(path).read_bytes())
        prior = store.view().get('operator_receipts', value['command_id'])
        if prior is not None and prior['command_sha256'] == digest(value):
            continue
        result.append(consume_one(store, value))
    return result


def validate_transition(view, batch):
    receipts = [u for u in batch.updates if u.collection == 'operator_receipts']
    if not receipts:
        return
    if len(receipts) != 1:
        raise StateStoreError('Consume one operator command per transaction.')
    u = receipts[0]
    r = validate_receipt(view.read_object(u.value))
    c = r['command']
    if (u.key != c['command_id'] or view.reference('operator_receipts', u.key) is not None
            or r['source_state_ref'] != view.state_ref.as_dict()):
        raise StateStoreError('Operator receipt identity/source mismatch.')
    if r['status'] == 'applied':
        probe = r['effects'][0]['payload'] if c['operation'] == 'resource.probe' else None
        if _effects(view, c, probe_result=probe) != r['effects']:
            raise StateStoreError('Operator effects do not match the explicit command.')
    elif not r['reason']:
        raise StateStoreError('Rejected operator command needs a reason.')
    actual = []
    for effect in batch.updates:
        if effect.collection == 'operator_receipts':
            continue
        if effect.collection not in resources.COLLECTIONS:
            raise StateStoreError('Operator resource command cannot write scientific state.')
        row = view.read_object(effect.value)
        if row['command_id'] != c['command_id']:
            raise StateStoreError('Resource effect has a different command source.')
        actual.append(dict(collection=effect.collection, payload=row['payload']))
    if actual != r['effects']:
        raise StateStoreError('Command effects must be committed atomically.')
