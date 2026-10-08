"""Prospective, source-bound reuse of a complete Method final under a document contract.

The old failure and never-dispatched retry remain immutable. This authorizes only
structural admission into the selected native Skill, not a scientific verdict.
"""
from .skill_contracts import canonical_sha256
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest

SCHEMA = 'edara.method-document-recovery/v1'
PREVIEW = 'edara.method-document-recovery-preview/v1'
COLLECTION = 'method_document_recoveries'
REUSE = 'edara.model-output-reuse/v2'


def current(view, invocation_id):
    return view.get(COLLECTION, invocation_id)


def excluded_calls(view):
    return {view.read_object(ref)['unsent_call_id'] for _, ref in view.references(COLLECTION)}


def artifact_schema(proposer, invocation):
    from .proposal_contracts import METHOD_DESIGN_SCHEMA, METHOD_DOCUMENT_SCHEMA
    model = getattr(proposer, 'model', None)
    transport = getattr(model, 'transport', None)
    journal = getattr(transport, 'journal', None)
    row = None if journal is None else current(journal.store.view(), invocation['invocation_id'])
    return METHOD_DOCUMENT_SCHEMA if row else METHOD_DESIGN_SCHEMA


def _candidate(view, prepared, payload):
    from .proposal_contracts import build_method_design, METHOD_DOCUMENT_SCHEMA
    from .proposal_skills import _METHOD_MODEL_FIELDS
    if not isinstance(payload, dict) or set(payload) != set(_METHOD_MODEL_FIELDS):
        raise StateStoreError('Document recovery requires all original Method output fields.')
    inp = prepared['invocation']['inputs']
    from .research_workspace_v2 import ResearchArtifactReadView
    candidate = ResearchArtifactReadView(view).read_json(inp['candidate_sha256'])
    return build_method_design(schema_version=METHOD_DOCUMENT_SCHEMA,
        candidate_sha256=inp['candidate_sha256'], evidence_view_sha256=inp['evidence_view_sha256'],
        evidence_ids=list(candidate['evidence_ids']), **payload)


def preview(view, invocation_id, *, _budget=None):
    from .output_composition import effective_payload
    from .output_context import scientific_prompt
    from .turn_state import pending_turn
    from .model_recovery import active_calls
    from .model_transport import research_request_sha256
    from .work_continuation import budget_evidence, check_money
    control = view.get('run_control', 'current')
    prepared_ref = view.reference('skill_invocations', invocation_id)
    if (control is None or control['status'] != 'paused' or prepared_ref is None
            or current(view, invocation_id) is not None or view.reference('executions', invocation_id)
            or view.references('subject_calls')):
        raise StateStoreError('Document recovery requires one unconsumed paused Method invocation and zero Subject.')
    prepared = view.read_object(prepared_ref); inv = prepared['invocation']
    turn = pending_turn(view)
    repair = view.get('repair_requests', inv['plan_node_id'])
    if (inv['capability_id'] != 'proposal.method.design' or prepared['skill_spec']['skill_version'] != 'v2'
            or repair is None or turn is None
            or view.reference('turn_invocations', turn['turn_id']) != prepared_ref
            or view.get('plan_nodes', inv['plan_node_id'])['node']['state'] != 'ready'):
        raise StateStoreError('Document recovery lost its original Policy-selected Method format repair.')
    feedback_ref = view.reference('output_feedback', repair['feedback_id'])
    feedback = view.read_object(feedback_ref)
    source_prepared = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
    if (source_prepared['invocation']['inputs'] != inv['inputs']
            or source_prepared['invocation']['capability_id'] != inv['capability_id']
            or source_prepared['skill_spec'] != prepared['skill_spec'] or not feedback['call_ids']):
        raise StateStoreError('Document recovery changed original selected inputs or Skill.')
    source_id = feedback['call_ids'][-1]
    source = view.get('model_calls', source_id)
    if source is None or source['phase'] != 'committed' or source['response_ref'] is None:
        raise StateStoreError('Document recovery requires a complete committed source response.')
    source_req = view.read_object(ObjectRef.parse(source['request_ref']))
    if source_req['operation_id'] != source_prepared['invocation']['invocation_id'] + ':model:proposer:0':
        raise StateStoreError('Document recovery may reuse only the original Method proposer final.')
    pending = [(key, call) for key, call in active_calls(view) if call['phase'] != 'committed']
    if len(pending) != 1:
        raise StateStoreError('Unrelated unresolved model calls prevent document recovery.')
    unsent_id, unsent = pending[0]
    req = view.read_object(ObjectRef.parse(unsent['request_ref']))
    connection = view.get('connection_recovery', unsent_id)
    untouched_connection = connection is None or (connection['phase'] == 'waiting' and connection['attempts'] == 0
        and all(connection[k] is None for k in ('first_failure_at','deadline','last_error','next_attempt_at','manual_resume_ref'))
        and connection['request_ref'] == unsent['request_ref'])
    if (unsent['phase'] != 'prepared' or unsent['response_ref'] is not None or unsent['usage'] is not None
            or req['operation_id'] != invocation_id + ':model:proposer:0'
            or not untouched_connection
            or any(view.read_object(r).get('invocation_id') == unsent_id for _, r in view.references('network_operations'))):
        raise StateStoreError('Document recovery cannot exclude a dispatched or uncertain-send request.')
    prompt = scientific_prompt(view, source_req).split('\n<output_correction>\n', 1)[0]
    context = view.read_object(ObjectRef.parse(source_req['context_ref']))
    next_context = view.read_object(ObjectRef.parse(req['context_ref']))
    if (scientific_prompt(view, req).split('\n<output_correction>\n', 1)[0] != prompt
            or context['messages'][0] != next_context['messages'][0]
            or source_req['model_identity'] != req['model_identity']):
        raise StateStoreError('Document recovery changed the scientific prompt, system or model identity.')
    payload = effective_payload(view, source_id)
    method = _candidate(view, prepared, payload)
    # Sole permitted incompatibility: one or more v1 document fields over 4096.
    from .proposal_contracts import build_method_design
    from edara.errors import ArtifactValidationError
    long_fields = [key for key in ('mechanism', 'intervention_location', 'baseline_difference') if len(payload[key]) > 4096]
    try:
        build_method_design(**{k: v for k, v in method.items() if k not in {'method_id', 'schema_version'}})
    except ArtifactValidationError:
        if not long_fields:
            raise StateStoreError('Document recovery does not match a short-field length failure.')
    else:
        raise StateStoreError('Source already meets the original contract; no document upgrade is needed.')
    receipts = [ObjectRef.parse(r) for r in feedback['receipt_refs']
        if view.read_object(ObjectRef.parse(r))['request_sha256'] == research_request_sha256(source_req['model_identity'], source_req['messages'])]
    if len(receipts) != 1:
        raise StateStoreError('Document recovery lacks its unique original paid receipt.')
    budget = budget_evidence(view) if _budget is None else _budget
    check_money(view, budget, 0)
    return dict(schema_version=PREVIEW, source_state_ref=view.state_ref.as_dict(), invocation_id=invocation_id,
        prepared_ref=prepared_ref.as_dict(), turn_ref=view.reference('turn_decisions', turn['turn_id']).as_dict(),
        feedback_ref=feedback_ref.as_dict(), source_call_id=source_id,
        source_call_ref=view.reference('model_calls', source_id).as_dict(), source_request_ref=source['request_ref'],
        source_response_ref=source['response_ref'], receipt_ref=receipts[0].as_dict(),
        unsent_call_id=unsent_id, unsent_call_ref=view.reference('model_calls', unsent_id).as_dict(),
        unsent_request_ref=unsent['request_ref'], connection_ref=(None if connection is None else view.reference('connection_recovery', unsent_id).as_dict()), payload_sha256=digest(payload), method_sha256=canonical_sha256(method),
        prompt_sha256=digest(prompt), long_fields=long_fields, budget_evidence=budget,
        additional_model_calls=0, additional_cost_microusd=0, scientific_verdict=None)


def validate(row):
    fields = {'schema_version','source_state_ref','invocation_id','prepared_ref','turn_ref','feedback_ref',
        'source_call_id','source_call_ref','source_request_ref','source_response_ref','receipt_ref',
        'unsent_call_id','unsent_call_ref','unsent_request_ref','connection_ref','payload_sha256','method_sha256','prompt_sha256',
        'long_fields','budget_evidence','additional_model_calls','additional_cost_microusd','scientific_verdict',
        'reason','created_at'}
    if (not isinstance(row, dict) or set(row) != fields or row['schema_version'] != SCHEMA
            or row['additional_model_calls'] != 0 or row['additional_cost_microusd'] != 0
            or row['scientific_verdict'] is not None or not isinstance(row['reason'], str) or not row['reason'].strip()
            or not isinstance(row['created_at'], str) or not row['created_at'].strip()):
        raise StateStoreError('Method document recovery fields differ.')
    StateRef.parse(row['source_state_ref'])
    for k in fields:
        if k.endswith('_ref') and k != 'source_state_ref' and row[k] is not None: ObjectRef.parse(row[k])
    return row


CODEC = ObjectCodec('method_document_recovery', SCHEMA, validate, 'artifact_json')


def apply(store, report, *, reason, created_at):
    if report != preview(store.view(), report['invocation_id']):
        raise StateStoreError('Document recovery preview is stale; inspect the exact current state again.')
    row = validate(dict(report, schema_version=SCHEMA, reason=reason, created_at=created_at))
    ref = store.put_object('method_document_recovery', row)
    store.commit(StateRef.parse(report['source_state_ref']), CommitBatch(
        (StateUpdate(COLLECTION, row['invocation_id'], ref),), audit_refs=(ref,), reason='method_document_recovery'))
    return dict(state_ref=store.head().as_dict(), recovery_ref=ref.as_dict(), additional_model_calls=0)


def reuse_output(view, *, role, ordinal, invocation_id, system, prompt, identity):
    row = current(view, invocation_id)
    if row is None: return None
    if role != 'proposer' or ordinal != 0 or view.reference('executions', invocation_id):
        raise StateStoreError('Method document recovery cannot authorize another model operation.')
    from .output_composition import effective_payload
    req = view.read_object(ObjectRef.parse(row['source_request_ref']))
    context = view.read_object(ObjectRef.parse(req['context_ref']))
    if digest(prompt) != row['prompt_sha256'] or system != context['messages'][0]['content'] or identity != req['model_identity']:
        raise StateStoreError('Document recovery consumer changed original scientific inputs.')
    payload = effective_payload(view, row['source_call_id'])
    if digest(payload) != row['payload_sha256']:
        raise StateStoreError('Document recovery lost its complete original final.')
    record = dict(schema_version=REUSE, invocation_id=invocation_id, call_id=row['source_call_id'],
        feedback_ref=row['feedback_ref'], prompt_sha256=row['prompt_sha256'], receipt_ref=row['receipt_ref'],
        document_recovery_ref=view.reference(COLLECTION, invocation_id).as_dict())
    return payload, view.read_object(ObjectRef.parse(row['receipt_ref'])), record


def validate_reuse(view, batch, update, value):
    row = current(view, value['invocation_id'])
    if row is None: raise StateStoreError('Method output reuse lacks its explicit recovery.')
    expected = dict(schema_version=REUSE, invocation_id=row['invocation_id'], call_id=row['source_call_id'],
        feedback_ref=row['feedback_ref'], prompt_sha256=row['prompt_sha256'], receipt_ref=row['receipt_ref'],
        document_recovery_ref=view.reference(COLLECTION, row['invocation_id']).as_dict())
    executions = [view.read_object(u.value) for u in batch.updates if u.collection == 'executions'
        and view.read_object(u.value)['prepared_ref'] == row['prepared_ref']]
    if (value != expected or update.key != row['invocation_id'] + ':proposer:0'
            or view.reference('output_reuses', update.key) or len(executions) != 1
            or executions[0]['skill_result']['outputs'].get('method_sha256') != row['method_sha256']
            or executions[0]['skill_result']['status'] != 'completed'):
        raise StateStoreError('Method document reuse changed content, execution or single consumption.')


def validate_transition(view, batch):
    for u in batch.updates:
        if u.collection == 'executions':
            execution = view.read_object(u.value)
            prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
            result = execution['skill_result']
            if prepared['invocation']['capability_id'] == 'proposal.method.design' and result['status'] == 'completed':
                from .research_workspace_v2 import ResearchArtifactReadView
                refs = tuple(r for r in batch.audit_refs if r.kind == 'research_artifact')
                method = ResearchArtifactReadView(view, staged_refs=refs).read_json(result['outputs']['method_sha256'])
                if method['schema_version'] == 'edara.method-design/v2':
                    row = current(view, prepared['invocation']['invocation_id'])
                    if row is None or result['outputs']['method_sha256'] != row['method_sha256'] or not any(
                            x.collection == 'output_reuses' and view.read_object(x.value).get('document_recovery_ref') ==
                            view.reference(COLLECTION, row['invocation_id']).as_dict() for x in batch.updates):
                        raise StateStoreError('Document Method execution lacks its exact offline source and reuse receipt.')
        if u.collection == 'model_calls' and u.key in excluded_calls(view):
            raise StateStoreError('The prepared document-recovery request must never be sent or consumed.')
        if u.collection != COLLECTION: continue
        if len(batch.updates) != 1 or u.value not in batch.audit_refs:
            raise StateStoreError('Document recovery must append alone with its audit reference.')
        row = validate(view.read_object(u.value))
        expected = preview(view, row['invocation_id'], _budget=row['budget_evidence'])
        if u.key != row['invocation_id'] or row != dict(expected, schema_version=SCHEMA, reason=row['reason'], created_at=row['created_at']):
            raise StateStoreError('Method document recovery does not match exact saved sources.')
