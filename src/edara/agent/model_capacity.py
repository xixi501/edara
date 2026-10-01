"""Explicit output capacity for one execution branch; frozen configs stay intact."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
from urllib.parse import urlsplit

from .store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes, digest
from .task_state import CAPSULE_SCHEMA, read_task_root

PROFILE_SCHEMA = 'edara.model-output-capacity-profile/v1'
PREVIEW_SCHEMA = 'edara.model-output-capacity-preview/v1'
GRANT_SCHEMA = 'edara.model-output-capacity-grant/v1'
COLLECTION = 'model_output_capacity'
CAPACITY = dict(request_output_token_bound=131072, model_context_window=1048576,
                output_reserve=131072, safety_margin=512)


def validate_profile(value):
    fields = {'schema_version', 'role', 'initial_max_tokens', *CAPACITY,
              'source_url', 'source_checked_on', 'provider_max_output_tokens'}
    if (not isinstance(value, dict) or set(value) != fields
            or value['schema_version'] != PROFILE_SCHEMA or value['role'] != 'proposer'
            or type(value['initial_max_tokens']) is not int or value['initial_max_tokens'] != 32768
            or type(value['provider_max_output_tokens']) is not int or value['provider_max_output_tokens'] != 393216
            or any(type(value[key]) is not int or value[key] != bound for key, bound in CAPACITY.items())):
        raise StateStoreError('Output capacity profile differs from the approved Proposer envelope.')
    if not isinstance(value['source_url'], str) or not isinstance(value['source_checked_on'], str):
        raise StateStoreError('Output capacity requires a dated provider source URL.')
    try:
        url = urlsplit(value['source_url'])
        date.fromisoformat(value['source_checked_on'])
        valid = url.scheme == 'https' and bool(url.netloc) and url.username is None and url.password is None
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise StateStoreError('Output capacity requires a dated provider source URL.')
    return value


def _baseline(view, root=None):
    from .model_budget_state import validate_model_authorization
    root = read_task_root(view) if root is None else root
    authorization = validate_model_authorization(json.loads(view.read_blob(ObjectRef.parse(root['budget_capsule']))))
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    return root, authorization, config


def _after(before, profile):
    from .model_budget_state import validate_model_authorization
    profile = validate_profile(profile)
    role = before['roles'].get('proposer')
    if role is None or role['request_output_token_bound'] > profile['request_output_token_bound']:
        raise StateStoreError('Output capacity cannot lower or create a model role authorization.')
    result = deepcopy(before)
    result['roles']['proposer'].update({key: profile[key] for key in CAPACITY})
    return validate_model_authorization(result)


def _binding(view, profile, root=None):
    root, before, config = _baseline(view, root)
    if config['roles']['proposer']['parameters']['max_tokens'] != profile['initial_max_tokens']:
        raise StateStoreError('Output capacity must preserve the frozen initial request size.')
    after = _after(before, profile)
    return dict(config_ref=root['config_capsule'], budget_ref=root['budget_capsule'],
                before=before['roles']['proposer'], after=after['roles']['proposer'])


def _read_grant(view, ref):
    if ref.kind != 'run_capsule' or ref.object_schema != CAPSULE_SCHEMA:
        raise StateStoreError('Output capacity requires an immutable run capsule.')
    value = json.loads(view.read_blob(ref))
    fields = {'schema_version', 'scope_id', 'source_state_ref', 'profile', 'profile_sha256',
              'config_ref', 'budget_ref', 'before', 'after', 'reason', 'created_at'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != GRANT_SCHEMA
            or not isinstance(value['scope_id'], str) or not value['scope_id']
            or not isinstance(value['reason'], str) or not value['reason'].strip()
            or not isinstance(value['created_at'], str) or not value['created_at'].strip()):
        raise StateStoreError('Output capacity grant fields differ.')
    source = StateRef.parse(value['source_state_ref'])
    if (source.run_id != view.state_ref.run_id or source.sequence > view.state_ref.sequence
            or view.state_ref_at(source.sequence) != source):
        raise StateStoreError('Output capacity source state differs.')
    profile = validate_profile(value['profile'])
    if digest(profile) != value['profile_sha256'] or any(value[key] != item for key, item in _binding(view, profile).items()):
        raise StateStoreError('Output capacity grant changed its frozen model or budget binding.')
    return value


def current_grant(view):
    from .stage_checkpoints import execution_scope
    scope = execution_scope(view)
    ref = view.reference(COLLECTION, scope)
    if ref is None:
        return None
    grant = _read_grant(view, ref)
    if grant['scope_id'] != scope:
        raise StateStoreError('Output capacity belongs to another execution branch.')
    return ref, grant


def effective_authorization(view, authorization):
    """Use only this fixed view's branch grant; historical views retain old semantics."""
    current = current_grant(view)
    return authorization if current is None else _after(authorization, current[1]['profile'])


def effective_role_settings(view, config):
    """Runtime clients and budget checks share the same effective role limits."""
    from .model_budget_state import read_model_authorization, LIMIT_FIELDS, CONTEXT_LIMIT_FIELDS
    authorization = read_model_authorization(view)
    roles = deepcopy(config['roles'])
    for name, setting in roles.items():
        effective = authorization['roles'][name]
        if setting['identity'] != effective['identity'] or setting['base_url'] != effective['base_url']:
            raise StateStoreError('Runtime model settings differ from their frozen authorization.')
        setting['limits'] = {key: value for key, value in effective.items()
                             if key in LIMIT_FIELDS | CONTEXT_LIMIT_FIELDS}
    return roles


def _quiescent(view):
    from .stage_checkpoints import execution_scope
    if execution_scope(view) == view.state_ref.run_id:
        raise StateStoreError('Output capacity requires an explicit checkpoint continuation branch.')
    from .model_recovery import active_calls
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'paused':
        raise StateStoreError('Output capacity can only be granted to a paused branch.')
    if (any(row['phase'] != 'committed' for _, row in active_calls(view))
            or any(view.read_object(ref)['phase'] != 'received' for _, ref in view.references('subject_calls'))):
        raise StateStoreError('Output capacity requires no active model or Subject requests.')


def preview(view, profile):
    from .stage_checkpoints import execution_scope
    profile = validate_profile(profile)
    _quiescent(view)
    current = current_grant(view)
    if current is not None and current[1]['profile'] != profile:
        raise StateStoreError('An existing branch capacity grant cannot be changed.')
    body = dict(schema_version=PREVIEW_SCHEMA, source_state_ref=view.state_ref.as_dict(),
                scope_id=execution_scope(view), profile=deepcopy(profile), profile_sha256=digest(profile),
                **_binding(view, profile), existing_grant=None if current is None else current[0].as_dict(),
                automatic_dispatch=False, inherited_on_restore=False)
    return dict(body, preview_sha256=digest(body))


def apply(store, report, *, expected_state_ref, reason, created_at):
    view = store.view()
    if StateRef.parse(expected_state_ref) != view.state_ref:
        raise StateStoreError('Run state changed before output capacity authorization.')
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Output capacity requires an explicit authorization reason.')
    if not isinstance(report, dict) or report != preview(view, report.get('profile')):
        raise StateStoreError('Output capacity preview changed; preview again.')
    from .model_budget_state import validate_model_budget_transition
    if validate_model_budget_transition not in store._validators.values():
        raise StateStoreError('Output capacity requires its budget transition validator.')
    if current_grant(view) is None:
        body = {key: report[key] for key in ('scope_id', 'source_state_ref', 'profile', 'profile_sha256',
                                             'config_ref', 'budget_ref', 'before', 'after')}
        body.update(schema_version=GRANT_SCHEMA, reason=reason.strip(), created_at=created_at)
        ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
        store.commit(view.state_ref, CommitBatch((StateUpdate(COLLECTION, body['scope_id'], ref),),
                                                reason='model_output_capacity_granted'))
    return dict(state_ref=store.head().as_dict(), **status(store.view()), automatic_dispatch=False)


def validate_transition(view, batch):
    from .stage_checkpoints import execution_scope
    updates = [item for item in batch.updates if item.collection == COLLECTION]
    if not updates:
        return
    _quiescent(view)
    if len(updates) != 1 or len(batch.updates) != 1:
        raise StateStoreError('Output capacity requires one standalone branch grant.')
    item = updates[0]
    grant = _read_grant(view, item.value)
    if (view.reference(COLLECTION, item.key) is not None or item.key != execution_scope(view)
            or grant['scope_id'] != item.key or grant['source_state_ref'] != view.state_ref.as_dict()):
        raise StateStoreError('Output capacity cannot overwrite or rebind branch history.')


def status(view):
    from .stage_checkpoints import execution_scope
    current = current_grant(view)
    return dict(active=current is not None, scope_id=execution_scope(view), inherited_on_restore=False,
                grant_ref=None if current is None else current[0].as_dict(),
                profile=None if current is None else current[1]['profile'],
                effective_proposer=None if current is None else current[1]['after'])
