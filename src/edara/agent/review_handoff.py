"""One prospective whole-Review handoff on the original frozen invocation."""
import json
from copy import deepcopy
from .store_v2 import ObjectCodec, ObjectRef, StateStoreError, StateUpdate, CommitBatch
from .skill_contracts import canonical_sha256 as digest

COLLECTION = 'review_handoffs'
SCHEMA = 'edara.review-handoff/v1'


def current(view, invocation_id):
    return view.get(COLLECTION, invocation_id) if invocation_id else None


def excluded_calls(view):
    return {key for _, ref in view.references(COLLECTION) for key in view.read_object(ref)['closed_calls']}


def for_operation(view, operation):
    invocation, sep, suffix = operation.partition(':model:scientific_reviewer:')
    row = current(view, invocation)
    return row if sep and row and operation == row['operation_id'] else None


def for_call(view, call):
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    return for_operation(view, request['operation_id'])


def facts(view, invocation_id):
    from .proposal_review_v3 import saved_full_inputs, build_materials, validate_final
    from .model_transport import read_provider_delivery, provider_response_content
    from .model_recovery import retryable, transfer
    from .proposal_review_readable import packet, messages
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'paused' or current(view, invocation_id):
        raise StateStoreError('Review handoff requires an exact paused invocation with no prior grant.')
    if view.references('subject_calls') or view.reference('executions', invocation_id):
        raise StateStoreError('Review handoff cannot replace a completed Review or collected Subject.')
    prepared = view.get('skill_invocations', invocation_id)
    if not prepared or prepared['invocation']['capability_id'] != 'proposal.design.review' or prepared['skill_spec']['skill_version'] != 'v5':
        raise StateStoreError('Readable handoff is scoped to the original v5 whole Review.')
    if view.get('plan_nodes', prepared['invocation']['plan_node_id'])['node']['state'] != 'ready':
        raise StateStoreError('Original scientific selection is no longer ready.')
    snapshot = view.reference('review_input_snapshots', invocation_id)
    frozen = saved_full_inputs(view, invocation_id)
    if snapshot is None or frozen is None:
        raise StateStoreError('Readable handoff requires the complete pre-send frozen snapshot.')
    sources = build_materials(frozen, whole_fields=True)
    evidence = [r['evidence_id'] for r in frozen['evidence_view'].get('evidence', [])]
    closed, ordinals, originals = {}, [], []
    prefix = invocation_id + ':model:scientific_reviewer:'
    for key, ref in view.references('model_calls'):
        call = view.read_object(ref); req = view.read_object(ObjectRef.parse(call['request_ref']))
        if not req['operation_id'].startswith(prefix): continue
        suffix = req['operation_id'][len(prefix):]
        if not suffix.isdigit(): raise StateStoreError('Whole Review has an unexpected operation identity.')
        ordinals.append(int(suffix)); originals.append((int(suffix), req))
        if call['phase'] == 'committed': raise StateStoreError('Whole Review has already consumed scientific output.')
        if call['phase'] == 'dispatched':
            interruption = view.get('model_interruptions', key)
            if interruption is None or not retryable(transfer(view, interruption)):
                raise StateStoreError('Do not close an in-flight or undiagnosed Review request.')
        elif call['phase'] == 'prepared':
            connection = view.get('connection_recovery', key)
            if connection and (connection['attempts'] or connection['first_failure_at'] is not None):
                raise StateStoreError('Unsent closure requires zero transport attempts.')
            if any(view.read_object(r)['invocation_id'] == key for _, r in view.references('network_operations')):
                raise StateStoreError('Unsent closure has network activity.')
        elif call['phase'] == 'received':
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])), model_id=req['model_identity']['model_id'], usage=call['usage'], view=view)
            if response['choices'][0].get('finish_reason') != 'length':
                from .output_feedback import ModelOutputError
                from edara.errors import ArtifactValidationError
                try:
                    from edara.llm.client import parse_json_response
                    payload, _ = parse_json_response(provider_response_content(response, allow_incomplete=True))
                    validate_final(payload, sources, [], [], evidence, original_ids=[s['source_id'] for s in sources])
                except (ValueError, TypeError, ModelOutputError, ArtifactValidationError): pass
                else: raise StateStoreError('A valid saved whole Review must be reused before paying again.')
        closed[key] = ref.as_dict()
    if not closed: raise StateStoreError('Readable recovery requires actual previous Review attempts.')
    from .model_recovery import active_calls
    if any(k not in closed and c['phase'] != 'committed' for k, c in active_calls(view)):
        raise StateStoreError('Unrelated unresolved work prevents the scoped Review trial.')
    if any(view.read_object(r)['phase'] != 'received' for _,r in view.references('network_operations')):
        raise StateStoreError('Unresolved network operation prevents handoff.')
    ordinal = max(ordinals) + 1
    parameters = deepcopy(max(originals, key=lambda x:x[0])[1]['parameters'])
    parameters.update(max_tokens=131072, request_options=dict(parameters['request_options'], stream=True))
    _, audit = packet(frozen)
    return dict(invocation_id=invocation_id, prepared_ref=view.reference('skill_invocations', invocation_id).as_dict(),
        snapshot_ref=snapshot.as_dict(), frozen_inputs_sha256=digest(frozen), closed_calls=closed,
        operation_id=prefix+str(ordinal), parameters=parameters, response_timeout_seconds=3600,
        max_actual_sends=1, messages_sha256=digest(messages(frozen)), delivery_audit=audit)


def cost_bound(view):
    from .work_continuation import _config
    from .model_budget_state import read_model_authorization
    from edara.llm.budget import _priced_microusd
    limits = read_model_authorization(view)['roles']['scientific_reviewer']
    if limits['request_output_token_bound'] < 131072:
        raise StateStoreError('Frozen reviewer capacity cannot fit the requested trial.')
    price = next(p for p in _config(view)['billing_policy']['pricing']
        if p['base_url'] == limits['base_url'] and p['model'] == limits['identity']['model_id'])
    return (_priced_microusd(limits['request_input_token_bound'], price['input_microusd_per_million_tokens'])
        + _priced_microusd(131072, price['output_microusd_per_million_tokens']))


def preview(view, invocation_id):
    from .work_continuation import budget_evidence, check_money
    body = facts(view, invocation_id)
    # Frozen full request bounds conservatively cover this one complete request.
    money = check_money(view, budget_evidence(view), cost_bound(view))
    return dict(source_state_ref=view.state_ref.as_dict(), **body, money=money)


def apply(store, report, *, reason, created_at):
    from .work_continuation import budget_evidence
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    if report != preview(store.view(), report['invocation_id']) or not reason or not reason.strip():
        raise StateStoreError('Review handoff preflight changed or reason is absent.')
    evidence = budget_evidence(store.view())
    row = dict(report, schema_version=SCHEMA, reason=reason, created_at=created_at,
        budget_evidence_ref=store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(evidence)).as_dict())
    ref = store.put_object('review_handoff', row)
    store.commit(store.head(), CommitBatch((StateUpdate(COLLECTION, row['invocation_id'], ref),),audit_refs=(ref,ObjectRef.parse(row['budget_evidence_ref'])),reason='readable_review_handoff'))
    return dict(state_ref=store.head().as_dict(), authorization_ref=ref.as_dict(), operation_id=row['operation_id'], automatic_dispatch=False)


def validate(value):
    if not isinstance(value,dict) or value.get('schema_version') != SCHEMA or value.get('max_actual_sends') != 1 or value.get('response_timeout_seconds') != 3600:
        raise StateStoreError('Invalid single-send Review authorization.')
    return value


def validate_transition(view, batch):
    from .work_continuation import check_money
    for u in batch.updates:
        if u.collection == COLLECTION:
            row = validate(view.read_object(u.value))
            expected = facts(view, u.key)
            evidence = json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
            extras={'schema_version','source_state_ref','money','reason','created_at','budget_evidence_ref'}
            if (len(batch.updates)!=1 or u.value.kind!='review_handoff' or set(row)!=set(expected)|extras
                    or row['source_state_ref']!=view.state_ref.as_dict() or any(row[k]!=v for k,v in expected.items())
                    or row['money']!=check_money(view,evidence,cost_bound(view)) or not row['reason'].strip()):
                raise StateStoreError('Review handoff changed its exact authority or campaign bound.')
        if u.collection == 'model_calls':
            call = view.read_object(u.value)
            if call['phase'] in {'prepared','dispatched'}:
                if u.key in excluded_calls(view): raise StateStoreError('Closed Review attempts cannot be dispatched again.')
                request = view.read_object(ObjectRef.parse(call['request_ref']))
                for _, ref in view.references(COLLECTION):
                    authorized = view.read_object(ref)
                    if (request['operation_id'].startswith(authorized['invocation_id'] + ':model:')
                            and request['operation_id'] != authorized['operation_id']):
                        raise StateStoreError('One-shot Review cannot create another operation.')
                grant = for_call(view, call)
                if grant:
                    req=view.read_object(ObjectRef.parse(call['request_ref']))
                    if 'retry' in call or req['parameters']!=grant['parameters']:
                        raise StateStoreError('Review trial cannot retry or change its explicit parameters.')
                    siblings=[k for k,r in view.references('model_calls') if k!=u.key and view.read_object(r)['request_ref']==call['request_ref']]
                    if siblings: raise StateStoreError('Single Review authorization has already been used.')


CODEC = ObjectCodec('review_handoff',SCHEMA,validate)


def trial_call(view, row):
    from .call_journal import _call_id
    return view.get('model_calls',_call_id(view.state_ref.run_id,row['operation_id']))


def stop_reason(view):
    from .review_trial_closure import closed, resume_blocker
    blocker = resume_blocker(view)
    if blocker:
        return blocker
    for _,ref in view.references(COLLECTION):
        row=view.read_object(ref)
        if closed(view, row['invocation_id']) is not None:
            continue
        if view.reference('executions',row['invocation_id']): return 'readable_review_delivered'
        call=trial_call(view,row)
        if call and call['phase']=='dispatched' and view.get('model_interruptions',call['call_id']):
            return 'readable_review_transport_failed'
    return None


def validate_request(view, prepared, request, prompt):
    from .proposal_review_v3 import saved_full_inputs
    from .proposal_review_readable import messages
    from .context_encoding import LITERAL_WIRE
    grant=current(view,prepared['invocation']['invocation_id'])
    frozen=saved_full_inputs(view,grant['invocation_id']) if grant else None
    if (not grant or request['operation_id']!=grant['operation_id'] or request['parameters']!=grant['parameters']
            or prompt!=json.loads(messages(frozen)['prompt'])):
        raise StateStoreError('Readable Review changed its full frozen scientific request.')
    from .model_budget_state import read_model_authorization
    from .research_revision import revision_system
    from .evidence_need_context import bound_context, CONTEXT_MARKER
    from .contracts import canonical_json_bytes
    reviewer=read_model_authorization(view)['roles']['scientific_reviewer']['identity']
    expected_system=revision_system(view,grant['invocation_id'],messages(frozen)['system'],role='scientific_reviewer')
    source_context=bound_context(view,prepared)
    if source_context is not None:
        expected_system += CONTEXT_MARKER + canonical_json_bytes(source_context).decode()
    if request['model_identity']!=reviewer or request['messages'][0]['content']!=expected_system:
        raise StateStoreError('Readable Review changed the independent reviewer or original system context.')
    capsule=view.read_object(ObjectRef.parse(request['context_ref']))
    if capsule.get('wire_encoding')!=LITERAL_WIRE or capsule['role']!='scientific_reviewer':
        raise StateStoreError('Readable Review requires literal complete input and its original independent role.')
