"""Policy-authorized compact regeneration, with the truncated call kept intact."""
from .store_v2 import ObjectRef, StateStoreError, StateUpdate, digest

INSTRUCTION = ('Generate a complete compact result from the original inputs. '
    'Preserve every required field, scientific condition and counterevidence. '
    'Reduce repetition and narrative length, not evidence or required coverage. '
    'Return complete JSON following the original output contract, including its '
    'repair-only scope if specified; do not continue a partial response.')


def plans_for(view, operation):
    return [(ref, view.read_object(ref)) for _, ref in view.references('context_plans')
            if view.read_object(ref)['cause'] == 'output_truncated'
            and view.read_object(ref)['operation_id'] == operation]


def route(view, plan):
    call=view.get('model_calls',plan['call_id']) if plan.get('call_id') else None
    if call is not None:
        from .proposal_delivery_admission import response_repair_available
        available = response_repair_available(view, view.read_object(ObjectRef.parse(call['request_ref'])))
        if available is not None:
            return 'context.output_compact' if available else None
        from .preparation_delivery import repair_available
        if not repair_available(view,view.read_object(ObjectRef.parse(call['request_ref']))):return None
    # Compact regeneration has its own finite allowance; it never consumes the
    # scientific Skill's model-output failures or resends a truncated request.
    return 'context.output_compact' if len(plans_for(view, plan['operation_id'])) <= 3 else None


def operation_for(view, operation):
    rows = plans_for(view, operation)
    if not rows:
        return operation
    ref, _ = max(rows, key=lambda item: item[1]['state_ref']['sequence'])
    if view.reference('context_resolutions', ref.sha256) is None:
        raise StateStoreError('Output regeneration requires its Policy management decision.')
    return operation + ':output:' + ref.sha256


def regeneration_prompt(view, plan, *, response_version=None):
    """Explicit prospective retry metadata; scientific inputs remain complete."""
    if plan['implementation'] != 'context-manager/v8':
        return plan['prompt']
    import json
    from .proposal_response_protocol import REQUEST_REPRESENTATION
    from .contracts import canonical_json_bytes
    body = json.loads(plan['prompt'])
    from .proposal_response_protocol import DELIVERY_V3
    if response_version == DELIVERY_V3:
        from .proposal_delivery_admission import response_progress
        body['response_delivery'] = dict(body.get('response_delivery', {}), schema_version=DELIVERY_V3)
        body['response_delivery'] = response_progress(view, plan['operation_id'], body)
    call = view.get('model_calls', plan['call_id'])
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    body['request_representation'] = REQUEST_REPRESENTATION
    body['response_attempt'] = dict(kind='expand_output', source_call_id=plan['call_id'],
        diagnostic_paths=[], previous_output_limit=request['parameters']['max_tokens'])
    if 'response_task' in body:
        body['response_task'] = dict(body['response_task'], attempt=body['response_task']['attempt'] + 1)
    return canonical_json_bytes(body).decode().strip()


def context_for(view, operation, *, limit=None, response_version=None):
    if ':output:' not in operation:
        return None
    original, sha = operation.rsplit(':output:', 1)
    ref = view.reference('context_plans', sha)
    if ref is None or view.reference('context_resolutions', sha) is None:
        raise StateStoreError('Output regeneration lacks its resolved management plan.')
    plan = view.read_object(ref)
    if plan['cause'] != 'output_truncated' or plan['operation_id'] != original:
        raise StateStoreError('Output regeneration changed its original operation.')
    from .context_management import capsule
    from .context_encoding import capsule_body
    from .contracts import canonical_json_bytes
    # Always restart from the original request, never recursively wrap retries.
    prior = plans_for(view, original)
    first = min(prior, key=lambda item: item[1]['state_ref']['sequence'])[1]
    snapshot = capsule_body(first['snapshot'])
    from .proposal_delivery_admission import response_body
    parsed = response_body(regeneration_prompt(view, plan, response_version=response_version)
        if plan['implementation'] == 'context-manager/v8' else first['prompt'])
    if parsed is not None:
        # Keep the complete original capsule once, with its JSON query decoded
        # as data instead of nesting and re-escaping the whole request string.
        snapshot = dict(snapshot, query=parsed)
    prompt = canonical_json_bytes(dict(original_request=snapshot,
        output_instruction=INSTRUCTION)).decode().strip()
    from .research_memory import ContextBudgetExceeded
    from .proposal_response_protocol import DELIVERY_V3
    if response_version == DELIVERY_V3:
        from .model_capacity import maximum_context_budget
        plan = dict(plan, budget=maximum_context_budget(view, plan['role']))
    try:
        return capsule(view, plan, system=plan['system'], prompt=prompt, limit=limit)
    except ContextBudgetExceeded as error:
        if plan['implementation'] == 'context-manager/v8':
            # The shared builder already captured the attempted representation.
            raise
        # Legacy replay preserves its historical snapshot rendering.
        # Capture the exact oversized regeneration request for input management.
        # This generous snapshot bound is never used for a provider request.
        bound = 4 * (len(prompt.encode()) + len(plan['system'].encode()) + 4096)
        error.management['snapshot'] = capsule(view, plan, system=plan['system'], prompt=prompt, limit=bound)
        raise


def validate_request(view, request, captured):
    if ':output:' not in request['operation_id']:
        return False
    from .proposal_response_protocol import DELIVERY_V3
    version = DELIVERY_V3 if request.get('capacity_decision') is not None else None
    if context_for(view, request['operation_id'], response_version=version) != captured:
        raise StateStoreError('Output regeneration changed its original input or instruction.')
    return True


def validate_plan(view, plan):
    from .model_transport import read_provider_delivery, provider_response_content, ProviderOutputTruncated
    call = view.get('model_calls', plan['call_id'])
    if call is None or call['phase'] != 'received':
        raise StateStoreError('Output management requires its saved unconsumed response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    if (request['operation_id'].split(':output:', 1)[0] != plan['operation_id']
            or view.read_object(ObjectRef.parse(request['context_ref'])) != plan['snapshot']
            or request['model_identity'] != plan['budget']['model_identity']):
        raise StateStoreError('Output management changed its source call or request.')
    snapshot = plan['snapshot']
    from .context_encoding import prompt_matches
    previous = plans_for(view, plan['operation_id'])
    if plan['implementation'] == 'context-manager/v8':
        if plan['prompt'] != scientific_prompt(view, request):
            raise StateStoreError('Prospective output management changed its actual request.')
    elif previous:
        original = min(previous, key=lambda item: item[1]['state_ref']['sequence'])[1]
        if plan['prompt'] != original['prompt'] or plan['system'] != original['system']:
            raise StateStoreError('Output regeneration changed the original scientific prompt.')
    elif not prompt_matches(snapshot, plan['prompt']):
        # A prior input-management plan may have replaced the prompt by its
        # audited excerpt projection before this provider response.
        from .context_management import merged_prompt
        from .research_memory import context_query
        managed = [ref for key, ref in view.references('context_plans')
                   if view.read_object(ref)['cause'] == 'input_capacity'
                   and view.read_object(ref)['operation_id'] == plan['operation_id']
                   and view.read_object(ref)['prompt'] == plan['prompt']
                   and view.reference('context_resolutions', key) is not None]
        if len(managed) != 1 or context_query(snapshot) != merged_prompt(view, managed[0]):
            raise StateStoreError('Output management changed the original scientific prompt.')
    if (snapshot['messages'][0]['content'] != plan['system']
            or plan['required_ids'] != sorted(snapshot['required_ids'])
            or plan['source_hashes'] != sorted({r['sha256'] for r in snapshot['source_refs']})):
        raise StateStoreError('Output management changed its captured source coverage.')
    response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    try:
        provider_response_content(response)
    except ProviderOutputTruncated:
        return
    raise StateStoreError('Output management requires provider-confirmed truncation.')


def execute(loop, turn, plan_ref, plan):
    from .context_management import RESULT_SCHEMA
    from .call_journal import ModelCallJournal
    view = loop.store.view()
    if turn['selected_action']['capability_id'] != route(view, plan):
        raise StateStoreError('Output management differs from its authorized action.')
    row = dict(schema_version=RESULT_SCHEMA, state_ref=view.state_ref.as_dict(),
        plan_ref=plan_ref.as_dict(), mode='output_compact', status='completed',
        sequence=len(plans_for(view, plan['operation_id'])) - 1,
        call_id=plan['call_id'], diagnostic='Truncated response retained; compact regeneration authorized.')
    ref = loop.store.put_object('context_management', row)
    return ModelCallJournal(loop.store).commit_science(plan['call_id'], (
        StateUpdate('context_management', ref.sha256, ref),
        StateUpdate('context_resolutions', plan_ref.sha256, ref),
        StateUpdate('turn_outcomes', turn['turn_id'], ref)),
        expected_head=view.state_ref, audit_refs=(plan_ref,))


def validate_result_transition(view, batch, update):
    from .context_management import validate_result
    row = validate_result(view.read_object(update.value))
    ref = ObjectRef.parse(row['plan_ref'])
    plan = view.read_object(ref)
    validate_plan(view, plan)
    if (row['mode'] != 'output_compact' or row['status'] != 'completed'
            or row['call_id'] != plan['call_id'] or row['state_ref'] != view.state_ref.as_dict()
            or row['sequence'] != len(plans_for(view, plan['operation_id'])) - 1
            or route(view, plan) is None):
        raise StateStoreError('Output management result changed its original truncated call.')
    expected = {('context_management', digest(row)), ('context_resolutions', ref.sha256)}
    actual = {(u.collection, u.key) for u in batch.updates if u.value == update.value}
    outcomes = [u for u in batch.updates if u.collection == 'turn_outcomes' and u.value == update.value]
    if len(outcomes) != 1 or actual != expected | {('turn_outcomes', outcomes[0].key)}:
        raise StateStoreError('Output management requires atomic result, release and Policy outcome.')
    turn = view.get('turn_decisions', outcomes[0].key)
    if (turn is None or turn['selected_action']['action_type'] != 'context_management'
            or turn['selected_action']['capability_id'] != route(view, plan)):
        raise StateStoreError('Output management has no corresponding Policy decision.')
    calls = [u for u in batch.updates if u.collection == 'model_calls']
    if (len(calls) != 1 or calls[0].key != plan['call_id']
            or view.read_object(calls[0].value)['phase'] != 'committed'):
        raise StateStoreError('Output management must consume its truncated call exactly once.')


def consumed_calls(view):
    from .context_list_batches import MODES
    return {view.read_object(ref)['call_id'] for _, ref in view.references('context_management')
            if view.read_object(ref)['mode'] == 'output_compact'
            or view.read_object(ref)['mode'] in MODES and view.read_object(ref)['batch_status'] != 'completed'} - {None}


def scientific_suffix(operation):
    return operation.split(':model:', 1)[1].split(':output:', 1)[0]


def scientific_prompt(view, request, *, response_version=None):
    """Original binding for consumers; actual messages remain in the capsule."""
    from .research_memory import context_query
    operation = request['operation_id']
    if ':output:' in operation:
        original, sha = operation.rsplit(':output:', 1)
        ref = view.reference('context_plans', sha)
        if ref is None or view.reference('context_resolutions', sha) is None:
            raise StateStoreError('Managed scientific request has no authorized original.')
        plan = view.read_object(ref)
        if plan['operation_id'] != original or plan['cause'] != 'output_truncated':
            raise StateStoreError('Managed scientific request changed its operation.')
        from .proposal_response_protocol import DELIVERY_V3
        version = DELIVERY_V3 if request.get('capacity_decision') is not None else response_version
        return regeneration_prompt(view, plan, response_version=version)
    if request.get('capacity_decision') is not None:
        return context_query(request)
    for key, ref in view.references('context_plans'):
        plan = view.read_object(ref)
        if (plan['cause'] == 'input_capacity' and plan['operation_id'] == operation
                and view.reference('context_resolutions', key) is not None):
            return plan['prompt']
    return context_query(request)
