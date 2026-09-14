"""User-supplied files bound to a paused run's committed execution card."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .contracts import canonical_json_bytes
from .experiment_resources import _file_identity
from .proposal_contracts import validate_complete_execution_card
from .store_v2 import (CommitBatch, ObjectCodec, StateRef, StateStoreError,
                       StateUpdate, _checked_path, _hash, _key)
from .task_state import read_task_root

SCHEMA = 'edara.experiment-resource-supply/v1'
COLLECTION = 'resource_supplies'


def _identifier(body):
    return 'supply-' + hashlib.sha256(canonical_json_bytes(body)).hexdigest()


def validate_supply(value):
    fields = {'schema_version','supply_id','source_state_ref','execution_card_sha256','asset_id',
              'identity','version','file_sha256','size_bytes','local_path','source_note','identity_check'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA:
        raise StateStoreError('Resource supply fields differ.')
    StateRef.parse(value['source_state_ref'])
    _hash(value['execution_card_sha256'])
    _hash(value['file_sha256'])
    _key(value['asset_id'])
    for key in ('identity','local_path','source_note'):
        if not isinstance(value[key], str) or not value[key].strip():
            raise StateStoreError('Resource supply requires its identity, location and provenance note.')
    if value['version'] is not None and (not isinstance(value['version'], str) or not value['version'].strip()):
        raise StateStoreError('Resource supply version is invalid.')
    if (type(value['size_bytes']) is not int or value['size_bytes'] < 0
            or value['identity_check'] not in {'declared_hash_matches','provider_declaration'}):
        raise StateStoreError('Resource supply size or identity evidence is invalid.')
    if value['supply_id'] != _identifier({k:v for k,v in value.items() if k != 'supply_id'}):
        raise StateStoreError('Resource supply identity differs from its content.')
    return dict(value)


CODEC = ObjectCodec('resource_supply', SCHEMA, validate_supply, 'artifact_json')


def _runtime_config(view):
    from .store_v2 import ObjectRef
    root = read_task_root(view)
    value = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    experiment = value.get('experiment')
    if not isinstance(experiment, dict):
        raise StateStoreError('Resource supply requires the frozen experiment configuration.')
    return experiment


def _asset(view, card_sha256, asset_id):
    ref = view.reference('research_artifacts', _hash(card_sha256))
    if ref is None:
        raise StateStoreError('Resource supply requires this run\'s committed execution card.')
    card = validate_complete_execution_card(view.read_object(ref))
    asset = next((a for a in card['assets'] if a['asset_id'] == asset_id), None)
    if asset is None or asset['origin'] == 'generated':
        raise StateStoreError('Resource supply must name a declared external asset.')
    return asset


def _root(view):
    from .runtime import local_directory
    return local_directory(_runtime_config(view)['resource_root'], must_exist=False) / 'supplied' / view.state_ref.run_id


def _paused(view):
    from .turn_state import pending_turn
    control = view.get('run_control','current')
    if control is None or control['status'] != 'paused' or pending_turn(view) is not None:
        raise StateStoreError('Supply resources while paused at a completed turn; preserve pending requests first.')


def validate_supply_transition(view, batch):
    updates = [u for u in batch.updates if u.collection == COLLECTION]
    if not updates:
        return
    if len(updates) != 1 or len(batch.updates) != 1 or batch.reason != 'user_resource_supplied' or batch.terminal:
        raise StateStoreError('A resource supply cannot also change scientific or control state.')
    _paused(view)
    update = updates[0]
    row = validate_supply(view.read_object(update.value))
    if ((update.value.kind,update.value.object_schema) != ('resource_supply',SCHEMA)
            or update.key != row['supply_id'] or view.reference(COLLECTION,update.key) is not None
            or row['source_state_ref'] != view.state_ref.as_dict()):
        raise StateStoreError('Resource supply is stale, repeated, foreign or overwrites history.')
    asset = _asset(view,row['execution_card_sha256'],row['asset_id'])
    expected_check = 'declared_hash_matches' if asset['expected_sha256'] is not None else 'provider_declaration'
    if (row['identity'] != asset['identity'] or row['version'] != asset['version']
            or row['identity_check'] != expected_check
            or (asset['expected_sha256'] is not None and row['file_sha256'] != asset['expected_sha256'])
            or Path(row['local_path']) != _root(view) / row['file_sha256']):
        raise StateStoreError('Resource supply differs from its declared asset or managed location.')


def supplied_resources(view, card_sha256, *, source_sequence=None):
    """Read only supplies committed by the invocation's fixed input state."""
    sequence = view.state_ref.sequence if source_sequence is None else source_sequence
    found = {}
    for _, ref in view.references(COLLECTION):
        row = view.read_object(ref)
        if row['execution_card_sha256'] != card_sha256 or row['source_state_ref']['sequence'] >= sequence:
            continue
        previous = found.get(row['asset_id'])
        if previous is None or previous['source_state_ref']['sequence'] < row['source_state_ref']['sequence']:
            found[row['asset_id']] = row
    return found


def resource_supply_catalog(view, card_sha256, *, source_sequence=None):
    """Return only retained files whose bytes still match their supply receipt."""
    catalog = {}
    for asset_id, row in supplied_resources(view, card_sha256, source_sequence=source_sequence).items():
        path = Path(row['local_path'])
        try:
            identity = _file_identity(path)
        except OSError:
            continue
        if identity == (row['file_sha256'], row['size_bytes']):
            catalog[asset_id] = path
    return catalog


def register_resource(store, *, execution_card_sha256, asset_id, file, source_note):
    """Copy supplied bytes once; append an input receipt, never readiness."""
    if validate_supply_transition not in store._validators.values():
        raise StateStoreError('This frozen run does not support resource registration.')
    view = store.view()
    _paused(view)
    asset = _asset(view,execution_card_sha256,asset_id)
    max_asset_bytes = _runtime_config(view).get('max_asset_bytes')
    if type(max_asset_bytes) is not int or max_asset_bytes <= 0:
        raise StateStoreError('Resource supply requires a positive frozen byte limit.')
    if not isinstance(source_note,str) or not source_note.strip():
        raise StateStoreError('Describe the supplied file\'s source and version; do not include credentials.')
    source = _checked_path(Path(file))
    if not source.is_file():
        raise StateStoreError('The supplied resource is not an existing regular file.')
    root = _checked_path(_root(view))
    root.mkdir(parents=True,exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.supply-',dir=root)
    temporary = Path(name)
    try:
        digest, size = hashlib.sha256(), 0
        with os.fdopen(fd,'wb') as target, source.open('rb') as handle:
            for block in iter(lambda:handle.read(1024*1024),b''):
                size += len(block)
                if size > max_asset_bytes:
                    raise StateStoreError('The supplied resource exceeds the frozen run byte limit.')
                digest.update(block)
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        sha = digest.hexdigest()
        if asset['expected_sha256'] is not None and sha != asset['expected_sha256']:
            raise StateStoreError('Supplied bytes differ from the execution card\'s declared hash.')
        destination = _checked_path(root/sha)
        if destination.exists():
            if _file_identity(destination) != (sha,size):
                raise StateStoreError('Previously retained resource bytes are corrupt.')
        else:
            temporary.replace(destination)
        previous = supplied_resources(view,execution_card_sha256).get(asset_id)
        if previous is not None and (previous['file_sha256'],previous['source_note']) == (sha,source_note.strip()):
            return dict(state_ref=view.state_ref.as_dict(),supply=previous,registered=False,
                        resource_status='awaiting_resource_recheck')
        body = dict(schema_version=SCHEMA,source_state_ref=view.state_ref.as_dict(),
            execution_card_sha256=execution_card_sha256,asset_id=asset_id,identity=asset['identity'],
            version=asset['version'],file_sha256=sha,size_bytes=size,local_path=str(destination),
            source_note=source_note.strip(),identity_check='declared_hash_matches' if asset['expected_sha256'] else 'provider_declaration')
        row = validate_supply(dict(supply_id=_identifier(body),**body))
        ref = store.put_object('resource_supply',row)
        state = store.commit(view.state_ref,CommitBatch((StateUpdate(COLLECTION,row['supply_id'],ref),),
            reason='user_resource_supplied'))
        return dict(state_ref=state.as_dict(),supply=row,registered=True,resource_status='awaiting_resource_recheck')
    finally:
        temporary.unlink(missing_ok=True)
