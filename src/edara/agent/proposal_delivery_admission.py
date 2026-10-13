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
    allowance = response_allowance(view, progress)
    if progress['work_id'] not in duties or (allowance['stage_remaining'] and allowance['total_remaining']):
        return None
    for feedback in sorted(feedbacks(view), key=lambda row: row['source_state_ref']['sequence'], reverse=True):
        if feedback['capability_id'] != invocation['capability_id']:
            continue
        for key in reversed(feedback['call_ids']):
            call = view.get('model_calls', key)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            body = response_body(scientific_prompt(view, request))
            old = None if body is None else body.get('response_delivery')
            if old is not None and all(old.get(key) == progress[key] for key in ('window_id', 'stage', 'work_id')):
                return feedback
    return None


def _response_binding(view, invocation, *, version=None):
    """Derive both allowance and scientific revision from immutable native inputs."""
    from .proposal_response_protocol import DELIVERY, DELIVERY_V2, DELIVERY_V3, STAGE_REMEDIES, MAX_TOTAL_REMEDIES, delivery_version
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
    active = delivery_version(view)
    version = version or active
    if (version not in {DELIVERY, DELIVERY_V2, DELIVERY_V3}
            or version == DELIVERY_V2 and active not in {DELIVERY_V2, DELIVERY_V3}
            or version == DELIVERY_V3 and active != DELIVERY_V3):
        raise StateStoreError('Response delivery version is not explicitly authorized.')
    return dict(schema_version=version, window_id=window, stage=stage,
        work_id=stage + ':' + str(revision),
        max_stage_remedies=STAGE_REMEDIES[stage] if version in {DELIVERY_V2, DELIVERY_V3} else 1,
        **(dict(max_total_remedies=MAX_TOTAL_REMEDIES) if version in {DELIVERY_V2, DELIVERY_V3} else {}))


def response_progress(view, operation, body):
    """Derive a stable window from task ancestry, never from prompt or Skill IDs."""
    from .proposal_response_protocol import STAGES
    prepared = view.get('skill_invocations', operation.split(':model:', 1)[0])
    if prepared is None:
        raise StateStoreError('Response delivery lacks its prepared scientific task.')
    version = body.get('response_delivery', {}).get('schema_version')
    progress = (_response_binding(view, prepared['invocation']) if version is None else
                _response_binding(view, prepared['invocation'], version=version))
    if (progress['stage'] != STAGES[body['operation']] or progress['stage'] == 'comparison'
            and str(body.get('inputs', {}).get('revision_round')) != progress['work_id'].split(':')[1]):
        raise StateStoreError('Response delivery changed its prepared responsibility or revision.')
    return progress


def _response_calls(view, progress, *, all_stages=False):
    from .output_context import scientific_prompt
    rows = []
    for key, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        body = response_body(scientific_prompt(view, request))
        old = None if body is None else body.get('response_delivery')
        if (isinstance(old, dict) and old.get('window_id') == progress['window_id']
                and (all_stages or old.get('stage') == progress['stage'])):
            rows.append((key, call, request, old))
    return rows


def _response_extras(view, rows):
    """Only a full first request per scientific duty is a baseline call.

    Fixed task IDs never create free calls. Old v1 calls share the same window
    and are counted, including failed or unsettled sends.
    """
    from .output_context import scientific_prompt
    sent = [row for row in rows if row[1]['phase'] != 'prepared']
    baselines = set()
    for _, _, request, delivery in sent:
        body = response_body(scientific_prompt(view, request))
        if body.get('response_task', {}).get('task_id', 'full') == 'full':
            baselines.add((delivery['stage'], delivery['work_id']))
    return len(sent) - len(baselines)


def response_allowance(view, progress):
    """Read-only remaining actual sends, shared across versions and restarts."""
    from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3, MAX_TOTAL_REMEDIES
    stage = _response_extras(view, _response_calls(view, progress))
    total = _response_extras(view, _response_calls(view, progress, all_stages=True))
    return dict(stage_used=stage, stage_remaining=max(0, progress['max_stage_remedies']-stage),
        total_used=total, total_remaining=max(0, (MAX_TOTAL_REMEDIES if
            progress['schema_version'] in {DELIVERY_V2, DELIVERY_V3} else 4)-total))


def response_repair_available(view, request):
    revisions = _revision_calls(view, request['operation_id'])
    if revisions is not None:
        return not any(call['phase'] != 'prepared' for call, _ in revisions)
    from .output_context import scientific_prompt
    body = response_body(scientific_prompt(view, request))
    if body is None:
        return None
    recorded = response_progress(view, request['operation_id'], body)
    if body.get('response_delivery') != recorded:
        raise StateStoreError('Response delivery changed its original allowance binding.')
    prepared = view.get('skill_invocations', request['operation_id'].split(':model:', 1)[0])
    progress = _response_binding(view, prepared['invocation'])
    remaining = response_allowance(view, progress)
    return remaining['stage_remaining'] > 0 and remaining['total_remaining'] > 0


def _admit_response_task(view, body, rows):
    """Validate the fixed retry schedule independently of operation names."""
    from .proposal_response_protocol import validate_response_task
    from .output_context import scientific_prompt
    task = body.get('response_task')
    if task is not None:
        validate_response_task(task)
        if body['response_delivery']['stage'] != 'comparison':
            raise StateStoreError('Fixed subtasks are only authorized for comparison.')
    task_id = task['task_id'] if task is not None else 'full'
    sent = [(call, request, response_body(scientific_prompt(view, request)))
            for _, call, request, _ in rows if call['phase'] != 'prepared']
    duty = body['response_delivery']['work_id']
    same = [(call, request, old) for call, request, old in sent
            if old['response_delivery']['work_id'] == duty
            and old.get('response_task', {}).get('task_id', 'full') == task_id]
    if task is not None and task['attempt'] != len(same):
        raise PartCapacityUnavailable('proposal_delivery_task_attempt: changing package or task IDs cannot reset attempts.')
    if len(same) >= 2:
        raise PartCapacityUnavailable('proposal_delivery_task_exhausted: preserve this fixed task after its one repair.')
    if same and task_id == 'full':
        full_rows = [row for row in rows if response_body(scientific_prompt(view, row[2])).get(
            'response_task', {}).get('task_id', 'full') == 'full']
        if _response_extras(view, full_rows) >= 1:
            raise PartCapacityUnavailable('proposal_delivery_full_remedy_exhausted: scientific revision cannot grant another full remedy.')
    reason = body.get('response_attempt')
    if not same and task_id == 'full':
        return  # Initial full duty, including its independently bound scientific revision.
    fields = {'kind', 'source_call_id', 'diagnostic_paths', 'previous_output_limit'}
    if not isinstance(reason, dict) or set(reason) != fields:
        raise StateStoreError('A further response request needs an explicit change justification.')
    if not isinstance(reason['diagnostic_paths'], list) or any(
            not isinstance(p, str) or not p.startswith('/') for p in reason['diagnostic_paths']):
        raise StateStoreError('Response repair requires precise diagnostic paths.')
    prior = next((row for row in sent if row[0]['call_id'] == reason['source_call_id']), None)
    if prior is None:
        raise StateStoreError('Response attempt lacks its source call in this window.')
    if same and reason['source_call_id'] != same[-1][0]['call_id']:
        raise StateStoreError('Targeted repair must address the latest attempt of this fixed task.')
    if not same:
        if reason['kind'] != 'fixed_subtask' or task is None:
            raise StateStoreError('A new fixed task must identify its changed responsibility.')
        return
    if reason['kind'] == 'repair_fields':
        if not reason['diagnostic_paths']:
            raise StateStoreError('Targeted repair cannot repeat a request with no identified gaps.')
    elif reason['kind'] == 'expand_output':
        if (type(reason['previous_output_limit']) is not int or
                reason['previous_output_limit'] != prior[1]['parameters']['max_tokens']):
            raise StateStoreError('Capacity remedy changed its original output limit.')
        # Actual growth is checked against the final rendered request parameters.
    else:
        raise PartCapacityUnavailable('proposal_delivery_no_change: another send needs specific repair or actual capacity.')


def _admit_response(view, operation, body):
    progress = response_progress(view, operation, body)
    if body.get('response_delivery') != progress:
        raise StateStoreError('Response delivery lacks its exact source-derived allowance.')
    rows = _response_calls(view, progress)
    from .proposal_response_protocol import delivery_version, DELIVERY_V3
    if (not any(row[2]['operation_id'] == operation for row in rows)
            and delivery_version(view) == DELIVERY_V3 and progress['schema_version'] != DELIVERY_V3):
        raise StateStoreError('New scientific requests must use the explicitly bound maximum-capacity delivery.')
    if any(row[2]['operation_id'] == operation and row[1]['phase'] in {'received', 'committed'} for row in rows):
        return  # Stored delivery is replay, not another provider send.
    if any(row[1]['phase'] == 'dispatched' for row in _response_calls(view, progress, all_stages=True)):
        raise PartCapacityUnavailable('proposal_delivery_unresolved_send: reconcile the saved send before another attempt.')
    sent = [row for row in rows if row[1]['phase'] != 'prepared']
    duties = {row[3]['work_id'] for row in sent}
    allowance = response_allowance(view, progress)
    if progress['work_id'] in duties and (not allowance['stage_remaining'] or not allowance['total_remaining']):
        raise PartCapacityUnavailable('proposal_delivery_exhausted: shared stage or chain remedies exhausted; preserve failures and stop.')
    from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
    if progress['schema_version'] in {DELIVERY_V2, DELIVERY_V3}:
        _admit_response_task(view, body, rows)


def check_response_capacity(view, operation, prompt, context):
    """Check this complete request; a future remedy has its own capacity check."""
    body = response_body(prompt)
    if body is None:
        return
    from .model_budget_state import context_budget_for_role
    response_progress(view, operation, body)
    from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
    if body.get('response_delivery', {}).get('schema_version') == DELIVERY_V3:
        from .model_capacity import maximum_context_budget
        limit = maximum_context_budget(view, context['role'])['input_limit']
    else:
        limit = context_budget_for_role(view, context['role'])['input_limit']
    if body.get('response_delivery', {}).get('schema_version') == DELIVERY_V2:
        from .task_state import read_task_root
        root = read_task_root(view)
        original = json.loads(view.read_blob(ObjectRef.parse(root['budget_capsule'])))
        limit = min(limit, original['roles'][context['role']]['request_input_token_bound'])
    if context['token_count'] > limit:
        raise PartCapacityUnavailable('proposal_response_capacity: complete input exceeds its current request limit; zero send.')


def check_response_attempt(view, body, parameters):
    """Validate real capacity gain after rendering, not an intention in a prompt."""
    from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3, classify_delivery
    if body is None or body.get('response_delivery', {}).get('schema_version') not in {DELIVERY_V2, DELIVERY_V3}:
        return
    reason = body.get('response_attempt', {})
    if reason.get('kind') != 'expand_output':
        return
    from .model_capacity import current_grant, PROFILE_V2
    grant = current_grant(view)
    if (body['response_delivery']['schema_version'] == DELIVERY_V2 and grant is not None
            and grant[1]['profile']['schema_version'] == PROFILE_V2):
        request_role = 'scientific_reviewer' if body['response_delivery']['stage'] in {'comparison', 'reviewer'} else 'proposer'
        capacity = grant[1]['profile']['roles'][request_role]
        if capacity['verification'] != 'endpoint_verified':
            raise PartCapacityUnavailable('proposal_delivery_unverified_capacity: upstream documentation does not verify this endpoint.')
    from .model_transport import read_provider_delivery
    call = view.get('model_calls', reason.get('source_call_id'))
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Capacity remedy has no complete provider delivery.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    raw, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    if classify_delivery(raw)['kind'] not in {'text_truncated', 'reasoning_only_truncated', 'empty_truncated'}:
        raise StateStoreError('Capacity remedy requires confirmed output truncation.')
    previous = request['parameters']
    required = (previous['max_tokens'] + 1 if body['response_delivery']['schema_version'] == DELIVERY_V3
                else min(65536, previous['max_tokens'] * 2))
    if parameters['max_tokens'] <= previous['max_tokens'] or parameters['max_tokens'] < required:
        raise PartCapacityUnavailable('proposal_delivery_no_capacity_gain: use a fixed subtask instead of repeating the exhausted request.')
    if any(parameters[k] != v for k, v in previous.items() if k != 'max_tokens'):
        raise StateStoreError('Output recovery cannot silently change model sampling or reasoning settings.')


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
