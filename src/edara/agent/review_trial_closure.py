"""Close one received, answerless Review trial without inventing scientific work."""
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate

COLLECTION = 'review_trial_closures'
SCHEMA = 'edara.review-trial-closure/v1'
PREVIEW_SCHEMA = 'edara.review-trial-closure-preview/v1'
DISPOSITION = 'received_final_missing_non_scientific_failure'
REVIEW_HANDOFF_REQUIRED = 'closed_review_revision_complete_review_handoff_required'


def closed(view, invocation_id):
    return view.get(COLLECTION, invocation_id) or view.get('review_round_closures', invocation_id)


def records(view):
    return [view.read_object(ref) for name in (COLLECTION, 'review_round_closures') for _, ref in view.references(name)]


def closed_invocations(view):
    return {row['invocation_id'] for row in records(view)}


def closed_turns(view):
    return {row['turn_id'] for row in records(view)}


def excluded_calls(view):
    return {key for row in records(view) for key in row.get('call_ids', [row['call_id']])}


def _facts(view, invocation_id):
    from .review_handoff import COLLECTION as GRANTS, current, trial_call
    from .proposal_review_v3 import saved_full_inputs
    from .model_recovery import active_calls
    from .model_transport import read_provider_delivery, provider_response_content
    from .turn_state import pending_turn
    from .skill_contracts import canonical_sha256
    control = view.get('run_control', 'current')
    grant = current(view, invocation_id)
    prepared_ref = view.reference('skill_invocations', invocation_id)
    if (closed(view, invocation_id) is not None or not grant or prepared_ref is None
            or control is None or control['status'] != 'paused'
            or control['reason_code'] != 'model_output_invalid'
            or (control.get('diagnostic') or {}).get('error_type') != 'final_missing'):
        raise StateStoreError('Trial closure requires an unclosed paused final_missing Review.')
    prepared = view.read_object(prepared_ref)
    invocation = prepared['invocation']
    snapshot_ref = view.reference('review_input_snapshots', invocation_id)
    frozen = saved_full_inputs(view, invocation_id)
    turn = pending_turn(view)
    if (view.references('subject_calls') or view.reference('executions', invocation_id)
            or invocation['capability_id'] != 'proposal.design.review'
            or prepared['skill_spec']['skill_version'] != 'v5'
            or prepared_ref.as_dict() != grant['prepared_ref'] or snapshot_ref is None
            or snapshot_ref.as_dict() != grant['snapshot_ref'] or frozen is None
            or canonical_sha256(frozen) != grant['frozen_inputs_sha256']
            or grant['max_actual_sends'] != 1 or grant['response_timeout_seconds'] != 3600
            or turn is None or turn['selected_action']['action_type'] != 'execute_skill'
            or turn['selected_action']['plan_node_id'] != invocation['plan_node_id']
            or view.reference('turn_invocations', turn['turn_id']) != prepared_ref
            or view.get('plan_nodes', invocation['plan_node_id'])['node']['state'] != 'ready'):
        raise StateStoreError('Trial closure lost its exact pending Review and frozen materials.')
    call = trial_call(view, grant)
    if (call is None or call['phase'] != 'received' or call['response_ref'] is None
            or call['usage'] is None or call['science_updates'] or 'retry' in call):
        raise StateStoreError('Trial closure cannot close in-flight, unknown or consumed delivery.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    if request['operation_id'] != grant['operation_id'] or request['parameters'] != grant['parameters']:
        raise StateStoreError('Trial closure changed the original single-send request.')
    response, attempt = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    choices = response.get('choices', [])
    if len(choices) != 1:
        raise StateStoreError('Trial closure requires one complete answerless response.')
    choice = choices[0]
    reasoning = choice.get('message', {}).get('reasoning_content')
    if (choice.get('finish_reason') not in {None, 'stop'}
            or provider_response_content(response, allow_incomplete=True).strip()
            or not isinstance(reasoning, str) or not reasoning.strip()):
        raise StateStoreError('Only received final_missing with nonempty reasoning may close; reuse any valid Review.')
    if any(key != call['call_id'] and item['phase'] != 'committed' for key, item in active_calls(view)):
        raise StateStoreError('Unrelated unresolved calls prevent trial closure.')
    network = [(key, ref) for key, ref in view.references('network_operations')]
    if any(view.read_object(ref)['phase'] != 'received' for _, ref in network):
        raise StateStoreError('Unresolved network delivery prevents trial closure.')
    connection_ref = view.reference('connection_recovery', call['call_id'])
    return dict(invocation_id=invocation_id, plan_node_id=invocation['plan_node_id'],
        grant_ref=view.reference(GRANTS, invocation_id).as_dict(), prepared_ref=prepared_ref.as_dict(),
        snapshot_ref=snapshot_ref.as_dict(), frozen_inputs_sha256=canonical_sha256(frozen),
        turn_id=turn['turn_id'], turn_ref=view.reference('turn_decisions', turn['turn_id']).as_dict(),
        control_ref=view.reference('run_control', 'current').as_dict(),
        call_id=call['call_id'], call_ref=view.reference('model_calls', call['call_id']).as_dict(),
        request_ref=call['request_ref'], response_ref=call['response_ref'], usage=call['usage'],
        connection_ref=None if connection_ref is None else connection_ref.as_dict(),
        network_refs=[ref.as_dict() for _, ref in network
                      if view.read_object(ref)['invocation_id'] == call['call_id']],
        diagnostic=dict(error_type='final_missing', finish_reason=choice.get('finish_reason'),
                        final_characters=0, reasoning_characters=len(reasoning)),
        # Captured delivery-time reservation, not the current settled campaign cost.
        delivery_budget_attempt=attempt, disposition=DISPOSITION, scientific_verdict=None), frozen


def preview(view, invocation_id, *, target, instructions, execution_id=None):
    from .research_revision import preview as revision_preview, pending_requests
    from .research_kernel import native_kernel
    from .plan_state import read_plan
    facts, frozen = _facts(view, invocation_id)
    if target != frozen['execution_preflight']['experiment_sha256'] or pending_requests(view):
        raise StateStoreError('Trial closure must request revision of its current frozen experiment only.')
    revision = revision_preview(view, target, instructions, execution_id=execution_id)
    producer = view.read_object(ObjectRef.parse(revision['execution_ref']))
    prepared = view.read_object(ObjectRef.parse(producer['prepared_ref']))
    if prepared['invocation']['capability_id'] != 'proposal.experiment.design':
        raise StateStoreError('Trial closure requires the active completed experiment producer.')
    queued = {node['node_id'] for node in read_plan(view)['nodes'] if node['state'] in {'pending', 'ready'}}
    if (queued != {facts['plan_node_id']} or not queued <= set(revision['impact']['invalidated_nodes'])
            or not native_kernel(view)._prioritized_revision_enabled()):
        raise StateStoreError('Existing revision priority cannot safely hold the old Review.')
    return dict(schema_version=PREVIEW_SCHEMA, source_state_ref=view.state_ref.as_dict(), **facts,
        revision=revision, producer_invocation_id=prepared['invocation']['invocation_id'],
        requires_matching_revision=True, resume_until='revision_complete', automatic_dispatch=False)


def validate(value):
    fields = {'schema_version', 'source_state_ref', 'invocation_id', 'plan_node_id', 'grant_ref',
        'prepared_ref', 'snapshot_ref', 'frozen_inputs_sha256', 'turn_id', 'turn_ref', 'control_ref',
        'call_id', 'call_ref', 'request_ref', 'response_ref', 'usage', 'connection_ref', 'network_refs',
        'diagnostic', 'delivery_budget_attempt', 'disposition', 'scientific_verdict', 'revision',
        'producer_invocation_id', 'requires_matching_revision', 'resume_until', 'automatic_dispatch', 'reason', 'created_at'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA
            or value['disposition'] != DISPOSITION or value['scientific_verdict'] is not None
            or value['requires_matching_revision'] is not True or value['resume_until'] != 'revision_complete'
            or value['automatic_dispatch'] is not False
            or not isinstance(value['reason'], str) or not value['reason'].strip()
            or not isinstance(value['created_at'], str) or not value['created_at'].strip()):
        raise StateStoreError('Trial closure fields differ from the non-scientific contract.')
    StateRef.parse(value['source_state_ref'])
    for field in ('grant_ref', 'prepared_ref', 'snapshot_ref', 'turn_ref', 'control_ref',
                  'call_ref', 'request_ref', 'response_ref'):
        ObjectRef.parse(value[field])
    return value


def apply(store, report, *, reason, created_at):
    revision = report['revision']
    expected = preview(store.view(), report['invocation_id'], target=revision['target_ref']['sha256'],
        instructions=revision['instructions'], execution_id=report['producer_invocation_id'])
    if report != expected:
        raise StateStoreError('Trial closure preview changed; inspect the current state again.')
    row = validate(dict(report, schema_version=SCHEMA, reason=reason, created_at=created_at))
    ref = store.put_object('review_trial_closure', row)
    store.commit(StateRef.parse(report['source_state_ref']), CommitBatch(
        (StateUpdate(COLLECTION, row['invocation_id'], ref),), audit_refs=(ref,),
        reason='received_answerless_review_trial_closed'))
    return dict(state_ref=store.head().as_dict(), closure_ref=ref.as_dict(),
                requires_matching_revision=True, resume_until='revision_complete', automatic_dispatch=False)


def matching_revision(view, row):
    from .research_revision import SCHEMA as REVISION_SCHEMA
    expected = row['revision']
    candidates = [view.read_object(ref) for _, ref in view.references('revision_requests')]
    candidates = [request for request in candidates if request['schema_version'] == REVISION_SCHEMA
        and all(request[key] == expected[key] for key in ('target_ref', 'execution_ref', 'instructions'))
        and request['source_state_ref']['sequence'] > row['source_state_ref']['sequence']]
    return candidates[0] if len(candidates) == 1 else None


def resume_blocker(view):
    from .research_revision import prioritized_request
    from .native_routing import native_routing_context
    from .research_kernel import native_kernel
    from .plan_state import read_plan
    for row in records(view):
        request = matching_revision(view, row)
        if request is None:
            return 'closed_review_requires_matching_revision'
        outcome = view.get('revision_outcomes', request['request_id'])
        if outcome is not None:
            if view.get('plan_nodes', row['plan_node_id'])['node']['state'] not in {'invalidated', 'superseded'}:
                return 'closed_review_revision_impact_missing'
            from .review_cycle import permits_closure
            if permits_closure(view, row):
                continue
            return REVIEW_HANDOFF_REQUIRED
        if not native_kernel(view)._prioritized_revision_enabled():
            return 'closed_review_revision_priority_unavailable'
        # A committed selection is already governed by the existing revision
        # transition validators; later pauses must not restart its old Review.
        if any(view.read_object(ref)['request_id'] == request['request_id']
               for _, ref in view.references('revision_selections')):
            continue
        from .turn_state import pending_turn
        from .parameterized_planning import turn_materials
        turn = pending_turn(view)
        if (turn is not None and turn['source_state_ref']['sequence'] >= request['source_state_ref']['sequence']
                and (turn['selected_action']['action_type'] == 'pause'
                     or (turn['selected_action']['action_type'] == 'propose_plan_delta'
                         and turn_materials(view, turn) in (["revision:" + request['request_id']],
                                                            ["supplement:" + request['request_id']])))):
            # Consume the already validated pause or exact revision planning
            # turn after an interruption, without another Policy decision.
            continue
        priority = prioritized_request(native_routing_context(view), read_plan(view))
        if priority is None or priority['request']['request_id'] != request['request_id']:
            return 'closed_review_revision_priority_unavailable'
    return None


def validate_transition(view, batch):
    additions = [u for u in batch.updates if u.collection == COLLECTION]
    if additions:
        update = additions[0]
        row = validate(view.read_object(update.value))
        report = preview(view, update.key, target=row['revision']['target_ref']['sha256'],
            instructions=row['revision']['instructions'], execution_id=row['producer_invocation_id'])
        expected = dict(report, schema_version=SCHEMA, reason=row['reason'], created_at=row['created_at'])
        if (len(batch.updates) != 1 or batch.terminal or update.value.kind != 'review_trial_closure'
                or update.key != row['invocation_id'] or row != expected):
            raise StateStoreError('Trial closure must append its exact failed delivery once.')
    closed_rows = records(view)
    if not closed_rows:
        return
    for update in batch.updates:
        if update.collection not in {'executions', 'skill_invocations', 'turn_decisions',
                                     'model_calls', 'network_operations', 'run_control', 'revision_requests'}:
            continue
        value = view.read_object(update.value)
        for row in closed_rows:
            request = matching_revision(view, row)
            complete = request is not None and view.get('revision_outcomes', request['request_id']) is not None
            from .review_cycle import permits_closure
            if complete and not permits_closure(view, row) and (
                    update.collection == 'skill_invocations'
                    and value['invocation']['capability_id'] == 'proposal.design.review'
                    or update.collection == 'turn_decisions'
                    and value['selected_action']['action_type'] == 'execute_skill'
                    and value['selected_action']['capability_id'] == 'proposal.design.review'):
                raise StateStoreError(REVIEW_HANDOFF_REQUIRED)
            blocked = False
            if update.collection == 'executions':
                blocked = update.key == row['invocation_id'] or value['prepared_ref'] == row['prepared_ref']
            elif update.collection == 'skill_invocations':
                blocked = value['invocation']['plan_node_id'] == row['plan_node_id']
            elif update.collection == 'turn_decisions':
                action = value['selected_action']
                blocked = action['action_type'] == 'execute_skill' and action['plan_node_id'] == row['plan_node_id']
            elif update.collection == 'model_calls':
                request = view.read_object(ObjectRef.parse(value['request_ref']))
                blocked = request['operation_id'].startswith(row['invocation_id'] + ':model:')
            elif update.collection == 'network_operations':
                blocked = value['invocation_id'] == row['call_id']
            elif update.collection == 'revision_requests' and matching_revision(view, row) is None:
                expected = row['revision']
                blocked = (value['schema_version'] != 'edara.research-revision-request/v1'
                    or any(value[key] != expected[key] for key in ('target_ref', 'execution_ref', 'instructions')))
            if blocked:
                raise StateStoreError('Closed Review cannot execute, resend, or substitute its required revision.')
        if update.collection == 'run_control' and value['status'] == 'running':
            blocker = resume_blocker(view)
            if blocker:
                raise StateStoreError(blocker)


CODEC = ObjectCodec('review_trial_closure', SCHEMA, validate)
