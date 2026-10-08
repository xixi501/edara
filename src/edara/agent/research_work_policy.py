"""Explicit development work admission; transport and monetary limits stay authoritative."""
from copy import deepcopy
import json

from .store_v2 import ObjectRef, StateStoreError, digest

SCHEMA = 'edara.research-work-policy/v1'
POLICY = dict(schema_version=SCHEMA, mode='budget_and_progress',
    identity_rule='scientific-lineage-and-atomic-duty/v1',
    progress_rule='source-bound-obligations-and-actions/v1')
FULL_POLICY = dict(POLICY, schema_version='edara.research-work-policy/v2',
    progress_rule='source-bound-actions-and-policy-alternatives/v2', input_strategy='full_first')


def full_input(value):
    return value == FULL_POLICY


def validate(value):
    if value not in (POLICY, FULL_POLICY):
        raise StateStoreError('Unsupported research work policy.')
    return deepcopy(value)


def effective(view, invocation=None):
    """Read only the policy authorized before this invocation's captured state."""
    cutoff = view.state_ref.sequence if invocation is None else invocation['source_state_ref']['sequence']
    from .stage_checkpoints import continuation_refs
    for _, ref in continuation_refs(view, cutoff=cutoff):
        row = view.continuation_metadata(ref)
        value = row.get('repair', {}).get('work_policy')
        if value is not None:
            return validate(value)
    root = view.get('task', 'root')
    if root is None:
        return None
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    value = config.get('work_policy')
    return None if value is None else validate(value)


def for_model(model):
    hook = getattr(model, 'research_work_policy', None)
    value = hook() if callable(hook) else None
    return None if value is None else validate(value)


def obligation_keys(issues):
    """Use source/field obligations, never changing prose as proof of progress."""
    keys = []
    for issue in issues or ():
        if not isinstance(issue, dict):
            continue
        keys.append({k: deepcopy(issue[k]) for k in
            ('source_id', 'source_ids', 'finding_id', 'relation_id', 'path', 'code', 'owner', 'kind') if k in issue})
    return sorted({digest(k): k for k in keys}.values(), key=digest)


def request_progress(*, lineage, role, purpose, identities, bindings, action, obligations=(), per_item=None, policy=None):
    """Atomic identities survive batch changes; bindings describe current required material."""
    ids = sorted(set(str(i) for i in identities))
    if not ids or not all(ids):
        raise StateStoreError('Development work requires nonempty atomic duties.')
    work_ids = [digest(dict(lineage=lineage, role=role, purpose=purpose, identity=i)) for i in ids]
    return dict(policy_sha256=digest(validate(policy or POLICY)), work_ids=work_ids,
        work_bindings={key: digest(dict(common=bindings, item=(per_item or {}).get(identity)))
            for key, identity in zip(work_ids, ids)}, action=action, obligations=obligation_keys(obligations))


def validate_progress(value):
    if (not isinstance(value, dict) or set(value) != {
            'policy_sha256', 'work_ids', 'work_bindings', 'action', 'obligations'}
            or value['policy_sha256'] not in {digest(POLICY), digest(FULL_POLICY)}
            or not isinstance(value['work_ids'], list) or not value['work_ids']
            or len(set(value['work_ids'])) != len(value['work_ids'])
            or any(not isinstance(x, str) or len(x) != 64 for x in value['work_ids'])
            or not isinstance(value['work_bindings'], dict) or set(value['work_bindings']) != set(value['work_ids'])
            or any(not isinstance(x, str) or len(x) != 64 for x in value['work_bindings'].values())
            or not isinstance(value['action'], str) or not value['action']
            or value['obligations'] != obligation_keys(value['obligations'])):
        raise StateStoreError('Development work progress binding differs.')
    return value


def admit(progress, attempts):
    """A previously attempted unchanged remedy is not another paid experiment."""
    from .proposal_composition import PartCapacityUnavailable
    validate_progress(progress)
    pending = set(progress['work_ids'])
    for row in attempts:
        old = row.get('work_progress')
        if old is None:
            continue
        validate_progress(old)
        same_obligation = (not old['obligations'] and not progress['obligations'] or
            bool({digest(x) for x in old['obligations']} & {digest(x) for x in progress['obligations']}))
        if (old['policy_sha256'] == progress['policy_sha256'] or progress['policy_sha256'] == digest(FULL_POLICY)) and old['action'] == progress['action'] and same_obligation:
            pending -= {key for key in old['work_ids'] if key in progress['work_bindings']
                and old['work_bindings'][key] == progress['work_bindings'][key]}
    if pending != set(progress['work_ids']):
        raise PartCapacityUnavailable('development_no_progress: this source-bound remedy already ran; repair or new reviewed material is required.')
    return progress


def admission_report(view, *, _budget=None):
    """Expose all frozen resource ceilings without granting additional authority."""
    from .task_state import read_task_root
    from .model_budget_state import read_model_authorization, context_budget_for_role, authorized_models
    from .run_control import control_config, remaining_budget, _report_budget
    from .effective_budget import captured_status
    root = read_task_root(view)
    auth = read_model_authorization(view)
    budget = _report_budget(view, _budget)
    usage = budget.models()
    from .model_capacity import cost_only, effective_capacity
    tracked = cost_only(view)
    roles = {}
    for role, limits in authorized_models(auth).items():
        roles[role] = dict(authorized={k:deepcopy(limits[k]) for k in (
            'max_calls','max_input_tokens','max_output_tokens','request_input_token_bound',
            'request_output_token_bound','model_context_window','output_reserve','safety_margin') if k in limits},
            used=usage[role], remaining={k:None if tracked else max(0,limits['max_'+k]-usage[role][k])
                for k in ('calls','input_tokens','output_tokens')}, context=context_budget_for_role(view,role) if role in auth['roles'] else None)
    from .context_wire_policy import effective as selected_wire
    return dict(work_policy=effective(view), context_wire_encoding=selected_wire(view), hard_budget=deepcopy(root['hard_budget']),
        control_limits=deepcopy(control_config(view)['limits']), remaining=remaining_budget(view, _budget=budget), roles=roles,
        captured_campaign=captured_status(view), cumulative_quotas='tracked' if tracked else 'enforced',
        capacities={role:effective_capacity(view,role) for role in auth['roles']} if tracked else None,
        context_helpers=[dict(plan_id=key,limits=deepcopy(view.read_object(ref).get('helper_limits')))
            for key,ref in view.references('context_plans') if view.read_object(ref).get('helper_limits')],
        note='Frozen authorization and captured usage; the shared campaign ledger is checked again before every send.')
