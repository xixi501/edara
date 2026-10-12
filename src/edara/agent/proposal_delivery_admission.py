"""Bound prospective paid Proposal work without rewriting saved requests."""
from __future__ import annotations

import json
from .store_v2 import ObjectRef, StateStoreError
from .research_work_policy import validate_progress
from .proposal_composition import PartCapacityUnavailable


def _revision_calls(view, operation):
    """One approved scientific author revision, without a new format allowance."""
    prepared = view.get('skill_invocations', operation.split(':model:', 1)[0])
    if prepared is None or prepared['invocation']['capability_id'] != 'proposal.hypothesis.compose':
        return None
    from .store_v2 import StateRef
    from .engineering_repair import active_repair
    source = view.at(StateRef.parse(prepared['invocation']['source_state_ref']))
    repair = active_repair(source)
    if repair is None or 'response_window' not in repair:
        return None
    invocation = prepared['invocation']
    if invocation['inputs'].get('hypothesis_set_sha256') in (None, '0'*64):
        raise StateStoreError('Response recovery cannot regenerate its initial candidates.')
    rows = []
    for key, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        other = view.get('skill_invocations', request['operation_id'].split(':model:', 1)[0])
        if (other is not None and other['invocation']['capability_id'] == 'proposal.hypothesis.compose'
                and other['invocation']['source_state_ref']['sequence'] > repair['response_window']['source_state_ref']['sequence']):
            rows.append((call, request))
    return rows


def response_body(prompt):
    """Identify only explicitly versioned four-stage requests."""
    from .proposal_response_protocol import VERSION, STAGES
    try:
        body = json.loads(prompt.split('\n<output_correction>', 1)[0])
    except (ValueError, TypeError, AttributeError):
        return None
    if (not isinstance(body, dict) or body.get('operation') not in STAGES
            or not isinstance(body.get('response_contract'), dict)
            or body['response_contract'].get('schema_version') != VERSION):
        return None
    return body


def response_invocation_enabled(view, invocation):
    from .store_v2 import StateRef
    from .proposal_delivery import enabled
    if invocation['capability_id'] not in {'proposal.hypothesis.select', 'proposal.method.design',
            'proposal.experiment.design', 'proposal.design.review'}:
        return False
    source = view.at(StateRef.parse(invocation['source_state_ref']))
    return (enabled(source) and 'agent/proposal_response_protocol.py' in
        source.source_manifest.get('package_sources', {}))


def response_exhausted_feedback(view, invocation):
    """New-window counters supersede old retry rules, never old fee records."""
    from .output_feedback import feedbacks
    from .output_context import scientific_prompt
    progress = _response_binding(view, invocation)
    rows = _response_calls(view, progress)
    sent = [row for row in rows if row[1]['phase'] != 'prepared']
    duties = {row[3]['work_id'] for row in sent}
    if progress['work_id'] not in duties or len(sent) - len(duties) < 1:
        return None
    for feedback in sorted(feedbacks(view), key=lambda row: row['source_state_ref']['sequence'], reverse=True):
        if feedback['capability_id'] != invocation['capability_id']:
            continue
        for key in reversed(feedback['call_ids']):
            call = view.get('model_calls', key)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            body = response_body(scientific_prompt(view, request))
            if body is not None and body.get('response_delivery') == progress:
                return feedback
    return None


def _response_binding(view, invocation):
    """Derive both allowance and scientific revision from immutable native inputs."""
    from .proposal_response_protocol import DELIVERY, STAGES
    from .store_v2 import digest, StateRef
    source = view.at(StateRef.parse(invocation['source_state_ref']))
    from .proposal_delivery import enabled
    if (not enabled(source) or 'agent/proposal_response_protocol.py' not in
            source.source_manifest.get('package_sources', {})):
        raise StateStoreError('Response contract is not authorized by its prepared source.')
    from .engineering_repair import active_repair
    repair = active_repair(source)
    window = (repair['response_window']['window_id'] if repair is not None and 'response_window' in repair
        else 'response-window-' + digest(dict(run_id=source.state_ref.run_id,
            task=source.reference('task', 'root').as_dict())))
    stage = {'proposal.hypothesis.select': 'comparison', 'proposal.method.design': 'method',
        'proposal.experiment.design': 'plan', 'proposal.design.review': 'reviewer'}[invocation['capability_id']]
    revision = 0
    if stage == 'comparison':
        ref = source.reference('research_artifacts', invocation['inputs']['hypothesis_set_sha256'])
        if ref is None:
            raise StateStoreError('Comparison delivery lost its native candidates.')
        revision = source.read_object(ref)['revision_round']
    if type(revision) is not int or revision not in (0, 1):
        raise StateStoreError('Comparison delivery has an invalid scientific revision round.')
    return dict(schema_version=DELIVERY, window_id=window, stage=stage,
        work_id=stage + ':' + str(revision), max_stage_remedies=1)


def response_progress(view, operation, body):
    """Derive a stable window from task ancestry, never from prompt or Skill IDs."""
    from .proposal_response_protocol import STAGES
    prepared = view.get('skill_invocations', operation.split(':model:', 1)[0])
    if prepared is None:
        raise StateStoreError('Response delivery lacks its prepared scientific task.')
    progress = _response_binding(view, prepared['invocation'])
    if (progress['stage'] != STAGES[body['operation']] or progress['stage'] == 'comparison'
            and str(body.get('inputs', {}).get('revision_round')) != progress['work_id'].split(':')[1]):
        raise StateStoreError('Response delivery changed its prepared responsibility or revision.')
    return progress


def _response_calls(view, progress):
    from .output_context import scientific_prompt
    rows = []
    for key, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        body = response_body(scientific_prompt(view, request))
        old = None if body is None else body.get('response_delivery')
        if (isinstance(old, dict) and old.get('window_id') == progress['window_id']
                and old.get('stage') == progress['stage']):
            rows.append((key, call, request, old))
    return rows


def response_repair_available(view, request):
    revisions = _revision_calls(view, request['operation_id'])
    if revisions is not None:
        return not any(call['phase'] != 'prepared' for call, _ in revisions)
    from .output_context import scientific_prompt
    body = response_body(scientific_prompt(view, request))
    if body is None:
        return None
    progress = response_progress(view, request['operation_id'], body)
    if body.get('response_delivery') != progress:
        raise StateStoreError('Response delivery changed its original allowance binding.')
    sent = [row for row in _response_calls(view, progress) if row[1]['phase'] != 'prepared']
    return len(sent) - len({row[3]['work_id'] for row in sent}) < 1


def _admit_response(view, operation, body):
    progress = response_progress(view, operation, body)
    if body.get('response_delivery') != progress:
        raise StateStoreError('Response delivery lacks its exact source-derived allowance.')
    rows = _response_calls(view, progress)
    if any(row[2]['operation_id'] == operation and row[1]['phase'] in {'received', 'committed'} for row in rows):
        return  # Stored delivery is replay, not another provider send.
    if any(row[1]['phase'] == 'dispatched' for row in rows):
        raise PartCapacityUnavailable('proposal_delivery_unresolved_send: reconcile the saved send before another attempt.')
    sent = [row for row in rows if row[1]['phase'] != 'prepared']
    duties = {row[3]['work_id'] for row in sent}
    extras = len(sent) - len(duties)
    if progress['work_id'] in duties and extras >= 1:
        raise PartCapacityUnavailable('proposal_delivery_exhausted: this stage already spent its one shared remedy; preserve failures and stop.')


def check_response_capacity(view, operation, prompt, context):
    """Reserve bounded initial repair headroom; every actual retry is checked again."""
    body = response_body(prompt)
    if body is None:
        return
    from .model_budget_state import context_budget_for_role
    progress = response_progress(view, operation, body)
    limit = context_budget_for_role(view, context['role'])['input_limit']
    sent = [row for row in _response_calls(view, progress) if row[1]['phase'] != 'prepared']
    reserve = 0 if any(row[3]['work_id'] == progress['work_id'] for row in sent) else min(16384, limit // 4)
    if context['token_count'] + reserve > limit:
        raise PartCapacityUnavailable('proposal_response_capacity: complete input lacks its bounded remedy headroom; zero send.')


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
    if _revision_calls(view, request['operation_id']) is not None:
        return False
    if response_body(scientific_prompt(view, request)) is not None:
        return False  # Unknown sends require reconciliation, never an invisible retry loop.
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
    revisions = _revision_calls(view, operation)
    if revisions is not None:
        if any(request['operation_id'] == operation and call['phase'] in {'received', 'committed'}
                for call, request in revisions):
            return
        if any(call['phase'] != 'prepared' for call, _ in revisions):
            raise PartCapacityUnavailable('proposal_delivery_exhausted: the one candidate scientific revision has been sent; no additional author format allowance.')
    body = response_body(prompt)
    if body is not None:
        return _admit_response(view, operation, body)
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
