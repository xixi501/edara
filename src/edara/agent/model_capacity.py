"""Explicit output capacity for one execution branch; frozen configs stay intact."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
from urllib.parse import urlsplit

from .store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes, digest
from .task_state import CAPSULE_SCHEMA, read_task_root

PROFILE_SCHEMA = 'edara.model-output-capacity-profile/v1'
PROFILE_V2 = 'edara.model-output-capacity-profile/v2'
PROFILE_V3 = 'edara.model-output-capacity-profile/v3'
MAX_AVAILABLE = 'max_available/v1'
DECISION_SCHEMA = 'edara.model-request-capacity/v1'
SCIENTIFIC_STAGES = ('comparison', 'method', 'plan', 'reviewer')
QUOTA_POLICY = 'shared_cost_only/v1'
PREVIEW_SCHEMA = 'edara.model-output-capacity-preview/v1'
GRANT_SCHEMA = 'edara.model-output-capacity-grant/v1'
COLLECTION = 'model_output_capacity'
CAPACITY = dict(request_output_token_bound=131072, model_context_window=1048576,
                output_reserve=131072, safety_margin=512)


def validate_profile(value):
    if isinstance(value, dict) and value.get('schema_version') == PROFILE_V3:
        return _validate_maximum_profile(value)
    if isinstance(value, dict) and value.get('schema_version') == PROFILE_V2:
        return _validate_generic_profile(value)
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


def _validate_maximum_profile(value):
    """Endpoint facts, not an initial request size or a new cumulative budget."""
    if (set(value) != {'schema_version', 'selection_policy', 'stages', 'roles'}
            or value['selection_policy'] != MAX_AVAILABLE
            or value['stages'] != list(SCIENTIFIC_STAGES)
            or not isinstance(value['roles'], dict)
            or set(value['roles']) != {'proposer', 'scientific_reviewer'}):
        raise StateStoreError('Maximum capacity must explicitly cover the four scientific stages.')
    from .kernel_contracts import _model_identity
    fields = {'identity', 'base_url', 'max_output_tokens', 'model_context_window',
              'safety_margin', 'reasoning_in_output', 'source_url', 'source_checked_on', 'verification'}
    for role, capability in value['roles'].items():
        if not isinstance(capability, dict) or set(capability) != fields:
            raise StateStoreError('Maximum capacity fields differ; no initial output limit is permitted.')
        _model_identity(capability['identity'], role + ' capability identity')
        endpoint = urlsplit(capability['base_url'])
        source = urlsplit(capability['source_url'])
        if (endpoint.scheme != 'https' or not endpoint.netloc or endpoint.username or endpoint.password
                or endpoint.query or endpoint.fragment
                or capability['base_url'] != capability['base_url'].strip().rstrip('/')
                or source.scheme != 'https' or not source.netloc or source.username or source.password):
            raise StateStoreError('Maximum capacity requires explicit credential-free endpoint and source URLs.')
        try:
            date.fromisoformat(capability['source_checked_on'])
        except (TypeError, ValueError) as exc:
            raise StateStoreError('Maximum capacity requires a dated source.') from exc
        if (any(type(capability[k]) is not int or capability[k] <= 0
                for k in ('max_output_tokens', 'model_context_window', 'safety_margin'))
                or capability['model_context_window'] <= capability['safety_margin'] + 1
                or type(capability['reasoning_in_output']) is not bool
                or capability['verification'] not in {'endpoint_verified', 'documented_pending_endpoint'}):
            raise StateStoreError('Maximum endpoint capacity is invalid.')
    return value


def select_maximum_output(capability, *, input_count, budget_output_limit):
    """Select once after complete rendering; all limits have an explicit source."""
    if capability['verification'] != 'endpoint_verified':
        raise StateStoreError('maximum_capacity_unverified: this endpoint capability is not confirmed.')
    if type(input_count) is not int or input_count < 0 or type(budget_output_limit) is not int:
        raise StateStoreError('Maximum capacity requires measured input and a budget output bound.')
    bounds = dict(endpoint=capability['max_output_tokens'],
        context=capability['model_context_window'] - input_count - capability['safety_margin'],
        budget=budget_output_limit)
    selected = min(bounds.values())
    if selected <= 0:
        raise StateStoreError('maximum_capacity_unavailable: no output fits the complete input and remaining budget.')
    return dict(max_tokens=selected, bounds=bounds,
        limiting_factors=sorted(name for name, bound in bounds.items() if bound == selected),
        timeout_seconds=900 * max(1, (selected + 65535) // 65536))


def validate_capacity_decision(value):
    fields = {'schema_version', 'operation_id', 'source_state_ref', 'profile_sha256', 'role',
        'capability', 'messages_sha256', 'sources_sha256', 'input_count', 'input_algorithm',
        'input_limit', 'capture_input_limit', 'max_tokens', 'limiting_factors', 'budget_evidence',
        'remaining', 'billing_input_token_upper_bound', 'billing_output_token_limit',
        'reserved_cost_microusd', 'request_wire_encoding', 'wire_sha256', 'timeout_seconds'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != DECISION_SCHEMA:
        raise StateStoreError('Maximum request capacity decision fields differ.')
    StateRef.parse(value['source_state_ref'])
    for key in ('profile_sha256', 'messages_sha256', 'sources_sha256', 'wire_sha256'):
        if not isinstance(value[key], str) or len(value[key]) != 64 or any(c not in '0123456789abcdef' for c in value[key]):
            raise StateStoreError('Maximum request capacity has an invalid identity.')
    if (value['role'] not in {'proposer', 'scientific_reviewer'}
            or value['input_algorithm'] != 'utf8-bytes-plus-framing/v1'
            or value['request_wire_encoding'] not in {'ascii-json/v1', 'utf8-json/v1'}
            or any(type(value[k]) is not int or value[k] <= 0 for k in
                ('input_limit', 'capture_input_limit', 'max_tokens', 'billing_input_token_upper_bound',
                 'billing_output_token_limit', 'timeout_seconds'))
            or any(type(value[k]) is not int or value[k] < 0 for k in ('input_count', 'reserved_cost_microusd'))
            or value['billing_output_token_limit'] != value['max_tokens']
            or not isinstance(value['limiting_factors'], list)
            or not set(value['limiting_factors']) <= {'endpoint', 'context', 'budget'}):
        raise StateStoreError('Maximum request capacity has invalid bounds.')
    return value


def _validate_generic_profile(value):
    if (set(value) != {'schema_version', 'quota_policy', 'roles'}
            or value['quota_policy'] != QUOTA_POLICY or not isinstance(value['roles'], dict)
            or not value['roles']):
        raise StateStoreError('Generic capacity profile fields differ.')
    fields = {'identity', 'base_url', 'initial_max_tokens', 'max_output_tokens',
        'model_context_window', 'safety_margin', 'reasoning_in_output',
        'source_url', 'source_checked_on', 'verification'}
    for role, capacity in value['roles'].items():
        if (not isinstance(role, str) or not role or not isinstance(capacity, dict)
                or set(capacity) != fields or not isinstance(capacity['identity'], dict)
                or not str(capacity['base_url']).startswith('https://')
                or any(type(capacity[k]) is not int or capacity[k] <= 0 for k in
                    ('initial_max_tokens', 'max_output_tokens', 'model_context_window', 'safety_margin'))
                or capacity['initial_max_tokens'] > capacity['max_output_tokens']
                or capacity['max_output_tokens'] + capacity['safety_margin'] >= capacity['model_context_window']
                or type(capacity['reasoning_in_output']) is not bool
                or capacity['verification'] not in {'endpoint_verified', 'documented_pending_endpoint'}):
            raise StateStoreError('Generic role capacity is invalid.')
        try:
            url = urlsplit(capacity['source_url'])
            date.fromisoformat(capacity['source_checked_on'])
            valid = url.scheme == 'https' and bool(url.netloc) and url.username is None and url.password is None
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise StateStoreError('Capacity requires a dated capability source.')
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
    if profile['schema_version'] == PROFILE_V3:
        # These facts authorize individual scientific requests, not Policy or
        # a replacement cumulative budget. Old role reservations stay intact.
        for name, capability in profile['roles'].items():
            role = before['roles'].get(name)
            if role is None or any(role[k] != capability[k] for k in ('identity', 'base_url')):
                raise StateStoreError('Maximum capacity differs from the frozen endpoint identity.')
        return deepcopy(before)
    if profile['schema_version'] == PROFILE_V2:
        if set(profile['roles']) != set(before['roles']):
            raise StateStoreError('Generic capacity must describe every configured research role.')
        result = deepcopy(before)
        result.update(schema_version='edara.agent-model-authorization/v3', quota_policy=QUOTA_POLICY)
        for name, capacity in profile['roles'].items():
            role = result['roles'].get(name)
            if role is None or any(role[k] != capacity[k] for k in ('identity', 'base_url')):
                raise StateStoreError('Capacity profile differs from the frozen endpoint identity.')
            role.update(model_context_window=capacity['model_context_window'],
                request_output_token_bound=capacity['max_output_tokens'],
                output_reserve=capacity['initial_max_tokens'], safety_margin=capacity['safety_margin'],
                request_input_token_bound=capacity['model_context_window']-capacity['initial_max_tokens']-capacity['safety_margin'])
        return validate_model_authorization(result)
    role = before['roles'].get('proposer')
    if role is None or role['request_output_token_bound'] > profile['request_output_token_bound']:
        raise StateStoreError('Output capacity cannot lower or create a model role authorization.')
    result = deepcopy(before)
    result['roles']['proposer'].update({key: profile[key] for key in CAPACITY})
    return validate_model_authorization(result)


def _binding(view, profile, root=None):
    root, before, config = _baseline(view, root)
    if profile.get('schema_version') in {PROFILE_V2, PROFILE_V3}:
        from .research_work_policy import effective
        if effective(view) is None or config.get('campaign') is None:
            raise StateStoreError('Shared-cost capacity requires development work and its original campaign.')
        after = _after(before, profile)
        return dict(config_ref=root['config_capsule'], budget_ref=root['budget_capsule'],
            before=before['roles'], after=after['roles'])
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
    profile = generic_profile(view) if current is None else current[1]['profile']
    return authorization if profile is None else _after(authorization, profile)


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
        capacity = generic_profile(view)
        if capacity is not None and capacity['schema_version'] == PROFILE_V2 and name in capacity['roles']:
            setting['parameters']['max_tokens'] = capacity['roles'][name]['initial_max_tokens']
    return roles


def generic_profile(view):
    current = current_grant(view)
    if current is not None and current[1]['profile']['schema_version'] in {PROFILE_V2, PROFILE_V3}:
        return current[1]['profile']
    from .retained_review import capacity_profile
    retained = capacity_profile(view)
    if retained is not None:
        return retained
    root = view.get('task', 'root')
    if root is not None:
        raw = view.read_blob(ObjectRef.parse(root['config_capsule']))
        # Early TaskRoot contracts allowed an opaque configuration capsule.
        # It cannot grant new capacity, and retains its original budget semantics.
        if not raw.lstrip().startswith(b'{'):
            return None
        config = json.loads(raw)
        profile = config.get('model_capacity')
        if profile is not None:
            return validate_profile(profile)
    return None


def cost_only(view):
    profile = generic_profile(view)
    return profile is not None and profile['schema_version'] == PROFILE_V2


def role_capacity(view, role):
    profile = generic_profile(view)
    return None if profile is None or profile['schema_version'] == PROFILE_V3 else deepcopy(profile['roles'].get(role))


def maximum_profile(view):
    from .resume_state import current
    binding = current(view)
    if binding is not None and binding.get('schema_version') == 'edara.resume-implementation/v4':
        return validate_profile(binding['capacity_profile'])
    from .engineering_repair import active_repair
    repair = active_repair(view)
    if repair is not None and repair.get('schema_version') == 'edara.engineering-repair/v6':
        return validate_profile(repair['capacity_transition']['profile'])
    profile = generic_profile(view)
    return profile if profile is not None and profile['schema_version'] == PROFILE_V3 else None


def request_capability(view, role):
    profile = maximum_profile(view)
    if profile is None or role not in profile['roles']:
        raise StateStoreError('maximum_capacity_missing: scientific request has no explicit endpoint capability.')
    _, original, _ = _baseline(view)
    _after(original, profile)
    return deepcopy(profile['roles'][role])


def maximum_context_budget(view, role, *, output_tokens=1):
    from .research_memory import build_context_budget
    capability = request_capability(view, role)
    return build_context_budget(role=role, model_identity=capability['identity'],
        tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
        request_bound=capability['model_context_window'] - capability['safety_margin'] - 1,
        model_context_window=capability['model_context_window'],
        output_reserve=output_tokens, safety_margin=capability['safety_margin'])


def effective_capacity(view, role):
    from .model_budget_state import context_budget_for_role, read_model_authorization
    limits = read_model_authorization(view)['roles'][role]
    capacity = role_capacity(view, role)
    return dict(role=role, model_identity=deepcopy(limits['identity']),
        input=context_budget_for_role(view, role), input_measurement='conservative_upper_bound',
        input_algorithm='utf8-bytes-plus-framing/v1',
        maximum_output_tokens=limits['request_output_token_bound'],
        capability=capacity, cumulative_quotas='tracked' if cost_only(view) else 'enforced')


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
                effective_proposer=None if current is None else current[1]['after'],
                **({'effective_roles':current[1]['after'], 'cumulative_quotas':'tracked'}
                   if current is not None and current[1]['profile']['schema_version'] == PROFILE_V2 else {}))


def output_limit(model, *, previous=None, default=32768):
    """One role-neutral growth rule; unavailable capacity leaves legacy replay intact."""
    hook = getattr(model, 'output_capacity', None)
    capacity = hook() if callable(hook) else None
    if capacity is None:
        return None
    requested = capacity['initial_max_tokens']
    if previous is not None:
        prior = previous.get('actual_max_tokens', previous['requested_max_tokens'])
        requested = max(requested, prior * (2 if previous['status'] == 'truncated' else 1))
    # This profile can only reduce the existing result. The original authorized
    # maximum remains enforced below and again at actual request admission.
    from .work_successor import PROFILE
    profile = getattr(model, 'delivery_profile', None)
    if callable(profile) and profile() == PROFILE:
        requested = min(requested, capacity['initial_max_tokens'])
    return min(requested, capacity['max_output_tokens'])


def validate_request_capacity(view, role, metadata):
    """A progress claim about capacity must have real, prospective authority."""
    capacity = role_capacity(view, role)
    selected = metadata.get('capacity_policy')
    if selected is None:
        return
    maximum = metadata.get('requested_output_tokens')
    if (selected != QUOTA_POLICY or capacity is None or type(maximum) is not int
            or not 0 < maximum <= capacity['max_output_tokens']):
        raise StateStoreError('Request capacity progress lacks its bound role authorization.')
