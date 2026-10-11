"""Declared resources are not verified resources or permission grants."""
from __future__ import annotations
from copy import deepcopy
import hashlib
from pathlib import Path
from urllib.parse import urlsplit

from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest

SCHEMA = 'edara.resource-record/v1'
PROFILE = 'edara.resource-profile/v1'
COLLECTIONS = {'resources', 'resource_grants', 'resource_verifications', 'resource_requests'}
KINDS = {'compute', 'data', 'model_api', 'environment', 'storage', 'network'}
ACTIONS = {'read', 'execute', 'download', 'install', 'use_api', 'expose_to_models'}
STAGES = {'design', 'collection', 'analysis'}
DECLARATION_FIELDS = {'resource_id', 'kind', 'description', 'locator', 'identity', 'available'}
GRANT_FIELDS = {'resource_id', 'declaration_sha256', 'actions', 'stages', 'max_bytes',
                'max_cost_microusd', 'allowed_hosts', 'revoked'}


def exact(value, fields, where):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise StateStoreError(where + ': fields differ.')
    return value


def string(value, where):
    if not isinstance(value, str) or not value.strip():
        raise StateStoreError(where + ': nonempty string required.')
    return value


def strings(value, allowed, where):
    if (not isinstance(value, list) or len(value) != len(set(value))
            or any(not isinstance(v, str) or (allowed is not None and v not in allowed) for v in value)):
        raise StateStoreError(where + ': invalid list.')
    return value


def declaration(value):
    exact(value, DECLARATION_FIELDS, 'resource')
    for k in ('resource_id', 'description', 'locator', 'identity'):
        string(value[k], 'resource.' + k)
    if value['kind'] not in KINDS or value['available'] not in ('declared', 'unavailable'):
        raise StateStoreError('resource.kind/available invalid.')
    location = urlsplit(value['locator'])
    if location.scheme in {'http', 'https'} and (location.username or location.password or location.query):
        raise StateStoreError('Resource URLs cannot contain credentials or signed query parameters.')
    return deepcopy(value)


def grant(value):
    exact(value, GRANT_FIELDS, 'resource grant')
    string(value['resource_id'], 'grant.resource_id')
    if not isinstance(value['declaration_sha256'], str) or len(value['declaration_sha256']) != 64:
        raise StateStoreError('Grant must bind an exact declaration.')
    strings(value['actions'], ACTIONS, 'grant.actions')
    strings(value['stages'], STAGES, 'grant.stages')
    strings(value['allowed_hosts'], None, 'grant.allowed_hosts')
    if any('/' in h or ':' in h or '*' in h or h != h.lower() for h in value['allowed_hosts']):
        raise StateStoreError('Grant hosts must be exact lowercase hostnames.')
    if any(type(value[k]) is not int or value[k] < 0 for k in ('max_bytes', 'max_cost_microusd')):
        raise StateStoreError('Grant limits must be explicit nonnegative integers.')
    if type(value['revoked']) is not bool:
        raise StateStoreError('Grant.revoked must be boolean.')
    return deepcopy(value)


def verification(value):
    exact(value, {'resource_id', 'declaration_sha256', 'verified', 'checks', 'checked_at'}, 'resource verification')
    if type(value['verified']) is not bool or not isinstance(value['checks'], dict):
        raise StateStoreError('Verification requires actual checks.')
    for k in ('resource_id', 'declaration_sha256', 'checked_at'):
        string(value[k], 'verification.' + k)
    return deepcopy(value)


def request(value):
    exact(value, {'request_id', 'requirement_id', 'source_refs', 'description', 'affected_nodes',
                  'alternatives', 'acceptance', 'cost_microusd', 'status', 'answers'} |
          ({'requirement_fingerprint'} if 'requirement_fingerprint' in value else set()), 'resource request')
    for k in ('request_id', 'requirement_id', 'description'):
        string(value[k], 'request.' + k)
    strings(value['affected_nodes'], None, 'request.affected_nodes')
    strings(value['alternatives'], None, 'request.alternatives')
    strings(value['acceptance'], None, 'request.acceptance')
    if (not value['source_refs'] or not value['acceptance'] or (value['cost_microusd'] is not None and
            (type(value['cost_microusd']) is not int or value['cost_microusd'] < 0)) or not isinstance(value['answers'], list)
            or value['status'] not in {'open', 'answered', 'validating', 'fulfilled', 'declined', 'deferred', 'withdrawn', 'superseded'}):
        raise StateStoreError('Resource request lacks sources, acceptance or status.')
    for ref in value['source_refs']:
        ObjectRef.parse(ref)
    if 'requirement_fingerprint' in value:
        fingerprint=value['requirement_fingerprint']
        if not isinstance(fingerprint,str) or len(fingerprint)!=64 or any(c not in '0123456789abcdef' for c in fingerprint):
            raise StateStoreError('Request requirement fingerprint must be a SHA256.')
        identity={'requirement_fingerprint':fingerprint}
    else:
        identity={k:value[k] for k in ('requirement_id','source_refs')}
    expected = 'resource-request-' + digest(identity)
    if value['request_id'] != expected:
        raise StateStoreError('Resource request identity differs from its obligation.')
    return deepcopy(value)


VALIDATE = {'resources': declaration, 'resource_grants': grant,
            'resource_verifications': verification, 'resource_requests': request}


def validate_record(value):
    exact(value, {'schema_version', 'collection', 'key', 'payload', 'source_state_ref', 'command_id'}, 'resource record')
    if value['schema_version'] != SCHEMA or value['collection'] not in COLLECTIONS:
        raise StateStoreError('Unknown resource record.')
    StateRef.parse(value['source_state_ref'])
    string(value['command_id'], 'resource.command_id')
    payload = VALIDATE[value['collection']](value['payload'])
    key = payload['request_id'] if value['collection'] == 'resource_requests' else payload['resource_id']
    if value['key'] != key:
        raise StateStoreError('Resource record key mismatch.')
    return value


CODEC = ObjectCodec('resource_record', SCHEMA, validate_record, 'artifact_json')


def get(view, collection, key):
    row = view.get(collection, key)
    return None if row is None else validate_record(row)['payload']


def update(store, collection, payload, *, command_id):
    key = payload['request_id'] if collection == 'resource_requests' else payload['resource_id']
    row = dict(schema_version=SCHEMA, collection=collection, key=key, payload=payload,
               source_state_ref=store.head().as_dict(), command_id=command_id)
    return StateUpdate(collection, key, store.put_object('resource_record', row))


def validate_transition(view, batch):
    relevant = [u for u in batch.updates if u.collection in COLLECTIONS]
    if not relevant:
        return
    receipts = {u.key: view.read_object(u.value) for u in batch.updates if u.collection == 'operator_receipts'}
    for u in relevant:
        row = validate_record(view.read_object(u.value))
        if (u.collection != row['collection'] or u.key != row['key']
                or row['source_state_ref'] != view.state_ref.as_dict()):
            raise StateStoreError('Resource update has stale source or collection.')
        receipt = receipts.get(row['command_id'])
        if receipt is None or receipt['status'] != 'applied':
            # Scientific requests and verification are admitted only with their native execution.
            if row['command_id'].startswith('native-resource-acquisition-'):
                from .resource_state import validate_resource_effect
            else:
                from .preparation import validate_resource_effect
            validate_resource_effect(view, batch, u, row)
        if u.collection == 'resource_grants':
            d = view.reference('resources', u.key)
            d = next((x.value for x in relevant if x.collection=='resources' and x.key==u.key),d)
            if d is None or row['payload']['declaration_sha256'] != d.sha256:
                raise StateStoreError('Grant belongs to a different resource declaration.')
        if u.collection == 'resource_verifications':
            d = view.reference('resources', u.key)
            d = next((x.value for x in relevant if x.collection=='resources' and x.key==u.key),d)
            if d is None or row['payload']['declaration_sha256'] != d.sha256:
                raise StateStoreError('Verification belongs to a different resource declaration.')


def permitted(view, resource_id, action, *, stage='design', size_bytes=0, host=None, require_verified=True):
    d = get(view, 'resources', resource_id)
    g = get(view, 'resource_grants', resource_id)
    v = get(view, 'resource_verifications', resource_id)
    ref = view.reference('resources', resource_id)
    if d is None or d['available'] == 'unavailable':
        return False
    if (g is None or g['revoked'] or g['declaration_sha256'] != ref.sha256
            or action not in g['actions'] or stage not in g['stages']
            or size_bytes > g['max_bytes'] or (host is not None and host not in g['allowed_hosts'])):
        return False
    if require_verified and (v is None or not v['verified'] or v['declaration_sha256'] != ref.sha256):
        return False
    return True


def local_probe(view, resource_id, *, checked_at):
    """No implicit network or credential probes; local content needs a read grant."""
    from .store_v2 import _checked_path
    d = get(view, 'resources', resource_id)
    if d is None:
        raise StateStoreError('Unknown resource.')
    if not permitted(view, resource_id, 'read', require_verified=False):
        raise StateStoreError('A local probe needs explicit read authorization.')
    checks = {}
    if d['kind'] in {'data', 'storage'}:
        p = _checked_path(Path(d['locator']))
        if not p.is_absolute():
            raise StateStoreError('Resource path must be absolute.')
        checks['exists'] = p.exists()
        if p.is_file():
            size = p.stat().st_size
            g = get(view, 'resource_grants', resource_id)
            if size > g['max_bytes']:
                raise StateStoreError('Resource exceeds its read limit.')
            h = hashlib.sha256()
            with p.open('rb') as f:
                for b in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(b)
            checks.update(size_bytes=size, sha256=h.hexdigest(), identity_matches=h.hexdigest() == d['identity'])
        elif p.is_dir():
            checks['directory'] = True
            checks['identity_matches'] = d['identity'] == 'directory'
    else:
        raise StateStoreError('Use the registered environment/API verification task for this resource kind.')
    return dict(resource_id=resource_id, declaration_sha256=view.reference('resources', resource_id).sha256,
                verified=bool(checks.get('exists') and checks.get('identity_matches')),
                checks=checks, checked_at=checked_at)


def snapshot(view, *, model_visible=False):
    rows = []
    for key, ref in view.references('resources'):
        d = get(view, 'resources', key)
        g = get(view, 'resource_grants', key)
        v = get(view, 'resource_verifications', key)
        if model_visible and not permitted(view, key, 'expose_to_models', require_verified=False):
            d = {k: d[k] for k in ('resource_id', 'kind', 'available')}
        rows.append(dict(declaration=d, declaration_ref=ref.as_dict(), grant=g, verification=v))
    requests = [get(view, 'resource_requests', key) for key, _ in view.references('resource_requests')]
    value=dict(schema_version='edara.resource-view/v2', source_state_ref=view.state_ref.as_dict(),
                resources=rows, requests=requests, configured_constraints=configured_constraints(view))
    from .resource_discovery import effective
    if effective(view) is not None:
        value['schema_version']='edara.resource-view/v3'
        from .resource_state import acquisitions
        value['discovery_manifests']=[dict(acquisition_ref=ref.as_dict(),inputs=row['payload']['inputs'],
            environment=row['payload']['environment'],files=[{k:f[k] for k in ('path','source','url','revision','sha256','size_bytes')} for f in row['payload']['files']])
            for ref,row in acquisitions(view)]
    return value


def validate_profile(value):
    exact(value, {'schema_version', 'resources'}, 'resource profile')
    if value['schema_version'] != PROFILE or not isinstance(value['resources'], list):
        raise StateStoreError('Invalid resource profile.')
    rows = [declaration(x) for x in value['resources']]
    if len({x['resource_id'] for x in rows}) != len(rows):
        raise StateStoreError('Duplicate resource declaration.')
    return value


def configured_constraints(view):
    """Whitelist explicit frozen configuration; never inspect environment secrets."""
    import json
    root=view.get('task','root')
    if root is None:return None
    config=json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    from .preparation_authority import capabilities
    analysis=config.get('analysis') or {};container=analysis.get('container') or {}
    roles=config.get('roles') or {}
    return dict(source_config_ref=root['config_capsule'],permission_ceiling=root['permission_ceiling'],
        allowed_capabilities=sorted(capabilities(view)),
        container={k:container[k] for k in ('image','cpus','memory_bytes','pids_limit') if k in container},
        analysis_timeout_seconds=analysis.get('timeout_seconds'),
        model_roles={name:{k:role[k] for k in ('identity','parameters') if k in role} for name,role in roles.items()},
        limits=dict(control=(config.get('control') or {}).get('limits'),hard_budget=config.get('hard_budget')),verification='Configuration declaration only; no current availability or additional grant implied.')


def discovered_profile(view):
    """Reusable declarations from explicitly configured resources, without grants."""
    constraints=configured_constraints(view)
    rows=[]
    if constraints:
        image=constraints['container'].get('image')
        if image:
            rows.append(dict(resource_id='configured-analysis-environment',kind='environment',
                description='Frozen analysis container; preparation requires explicit verification and a design-stage grant.',
                locator=image,identity=image,available='declared'))
    return validate_profile(dict(schema_version=PROFILE,resources=rows))
