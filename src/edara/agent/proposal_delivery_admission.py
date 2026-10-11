"""Bound prospective paid Proposal work without rewriting saved requests."""
from __future__ import annotations

import json
from .store_v2 import ObjectRef, StateStoreError
from .research_work_policy import validate_progress
from .proposal_composition import PartCapacityUnavailable


def _progress(prompt):
    try:
        body = json.loads(prompt.split('\n<output_correction>', 1)[0])
    except json.JSONDecodeError:
        # Non-composition consumers can use prose prompts; their own validators apply.
        return None
    if not isinstance(body, dict):
        return None
    if not body.get('operation', '').startswith('proposal.composition.'):
        return None
    meta = body.get('inputs', {}).get('composition', {})
    if meta.get('implementation') in {'proposal-parts/v10', 'proposal-parts/v11'}:
        from .work_successor import PROFILE
        if meta.get('delivery_profile') != PROFILE or 'work_progress' not in meta:
            raise StateStoreError('Registered readable delivery lacks mandatory progress/profile metadata.')
        if meta.get('role') not in {'proposer', 'scientific_reviewer'}:
            raise StateStoreError('Registered readable delivery lacks its actual model role.')
        return validate_progress(meta['work_progress'])
    if 'delivery_profile' in meta:
        raise StateStoreError('A legacy request cannot claim a new delivery profile.')
    if meta.get('role') != 'proposer' or 'work_progress' not in meta:
        return None
    return validate_progress(meta['work_progress'])


def _strategy(prompt):
    try:
        meta = json.loads(prompt.split('\n<output_correction>', 1)[0]).get('inputs', {}).get('composition', {})
    except (json.JSONDecodeError, AttributeError):
        return None
    return meta.get('delivery_profile')


def transport_allowance(view, call, index):
    """The registered profile has one transfer replacement across its two deliveries."""
    from .output_context import scientific_prompt
    from .work_successor import PROFILE
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    if ':model:proposer:' not in request['operation_id']:
        return None
    prompt = scientific_prompt(view, request)
    if _strategy(prompt) != PROFILE:
        return None
    if index != 1:
        return False
    progress = _progress(prompt)
    for _, ref in view.references('model_calls'):
        previous = view.read_object(ref)
        if not previous.get('retry'):
            continue
        prior_request = view.read_object(ObjectRef.parse(previous['request_ref']))
        if prior_request['operation_id'] == request['operation_id']:
            continue
        prior_prompt = scientific_prompt(view, prior_request)
        if _strategy(prior_prompt) != PROFILE:
            continue
        old = _progress(prior_prompt)
        if any(old['work_bindings'].get(key) == binding for key, binding in progress['work_bindings'].items()):
            return False
    return True


def admit(view, operation, prompt):
    """One generation plus one targeted repair per unchanged atomic binding.

    Existing received results are free replay, even when an older algorithm
    produced more attempts. A transport replacement shares its operation and
    cannot reset the formal-attempt count. Renaming a node or changing a batch
    cannot reset the source-bound atomic duties.
    """
    from .output_context import scientific_prompt
    profile = _strategy(prompt)
    if ':model:proposer:' not in operation and profile is None:
        return
    progress = _progress(prompt)
    if progress is None:
        return
    # Resolve immutable managed prompts once, not once per historical call.
    from .research_memory import context_query
    managed = {}
    for key, ref in view.references('context_plans'):
        plan = view.read_object(ref)
        if plan['cause'] == 'input_capacity' and view.reference('context_resolutions', key) is not None:
            managed.setdefault(plan['operation_id'], plan['prompt'])
    prior = {key: set() for key in progress['work_ids']}
    for _, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        old_operation = request['operation_id']
        if old_operation == operation:
            if call['phase'] in {'received', 'committed'}:
                return
            continue
        if ':model:proposer:' not in old_operation and ':model:scientific_reviewer:' not in old_operation:
            continue
        source = (scientific_prompt(view, request) if ':output:' in old_operation else
            managed[old_operation] if old_operation in managed else context_query(request))
        old = _progress(source)
        if old is None or _strategy(source) != profile:
            continue
        for key in prior:
            if old['work_bindings'].get(key) == progress['work_bindings'][key]:
                prior[key].add(old_operation)
    if any(len(operations) >= 2 for operations in prior.values()):
        raise PartCapacityUnavailable('proposal_delivery_exhausted: unchanged material already used '
            'its generation and one repair; preserve responses and fees, then change material or delivery strategy.')
    if any(prior.values()) and not progress['action'].startswith((
            'repair_fields', 'repair_format', 'expand_output/', 'generate_split/', 'repair_dependency')):
        raise PartCapacityUnavailable('proposal_delivery_no_remedy: unchanged material requires '
            'a source-bound targeted repair, not another generation.')
