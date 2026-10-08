"""One prospective, exact-phase cited-answer recovery; old failures stay immutable."""
from copy import deepcopy
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .skill_contracts import canonical_sha256 as digest

SCHEMA = 'edara.review-citation-recovery/v1'
PREVIEW = 'edara.review-citation-recovery-preview/v1'
COLLECTION = 'review_citation_recoveries'
VARIANT = 'cited_low'
ERROR = 'Assessment needs a concrete original field, not a material root.'


def key(invocation, phase):
    return invocation + ':' + phase


def current(view, invocation, phase):
    return view.get(COLLECTION, key(invocation, phase))


def references(view, invocation):
    return {view.read_object(ref)['phase']:ref.as_dict() for _,ref in view.references(COLLECTION)
            if view.read_object(ref)['invocation_id'] == invocation}


def citation_paths(inputs, phase):
    from . import proposal_review_readable as readable
    question = next(q for q in readable.questions(inputs) if q['question_id'] == phase)
    source = question['required_source']
    if source is None:
        raise StateStoreError('Citation recovery needs one exact required source.')
    paths = []
    def visit(value, path):
        if readable._specific_reference(inputs, path):
            paths.append(path)
        elif isinstance(value, dict):
            for k,v in sorted(value.items()): visit(v, path + '/' + readable._escape(k))
        else:
            for i,v in enumerate(value): visit(v, path + '/' + str(i))
    visit(readable.pointer(inputs, source), source)
    return dict(required_source=source, concrete_paths=paths)


def failure_facts(view, invocation, phase):
    from . import proposal_review_staged as staged
    from .proposal_review_v3 import saved_full_inputs
    inputs = saved_full_inputs(view, invocation)
    first = staged.saved_call(view, invocation, phase, 'default')
    second = staged.saved_call(view, invocation, phase, 'repair')
    if not first or not second or any(c['phase'] not in {'received','committed'} or not c['response_ref'] for c in (first,second)):
        raise StateStoreError('Citation recovery needs both durable completed deliveries.')
    category,payload,error = staged.classify(view,first,inputs,phase,{})
    if category != 'format_invalid' or error != ERROR or staged.classify(view,second,inputs,phase,{})[0] != 'truncated':
        raise StateStoreError('Citation recovery does not match the exact two-stage failure.')
    return inputs, payload, first, second


def feedback(view, invocation, phase):
    row = current(view, invocation, phase)
    if row is None: raise StateStoreError('Cited-answer recovery lacks its exact grant.')
    inputs,payload,first,second = failure_facts(view,invocation,phase)
    if (digest(inputs) != row['frozen_inputs_sha256'] or digest(payload) != row['original_payload_sha256']
            or [c['response_ref'] for c in (first,second)] != row['response_refs']):
        raise StateStoreError('Citation recovery materials or source responses changed.')
    return dict(category='citation_invalid_then_reasoning_truncated', error=ERROR,
        original_formal_answer=payload, citation_contract=citation_paths(inputs,phase),
        instruction='Repair the supplied formal answer with scientifically relevant exact original field citations. '
        'Return the complete three-field answer; do not reproduce materials or private reasoning. '
        'Keep scientific blockers unless the original materials justify a correction. Metadata identifiers alone '
        'are not scientific grounds. All original strict validation still applies.')


def preview(view, invocation, phase, *, _budget=None):
    from . import review_cycle as cycle, proposal_review_staged as staged
    from .work_continuation import budget_evidence, check_money, _config
    from .model_budget_state import read_model_authorization
    from edara.llm.budget import _priced_microusd
    control = view.get('run_control','current')
    if (control is None or control['status'] != 'paused' or current(view,invocation,phase)
            or view.references('subject_calls') or view.reference('executions',invocation)):
        raise StateStoreError('Citation recovery requires an ungranted paused phase and zero Subject.')
    row = view.get(cycle.ROUNDS,invocation)
    base = cycle.round_facts(view,invocation)
    if row is None or any(row[k] != base[k] for k in base):
        raise StateStoreError('Citation recovery lost its exact frozen round and dependencies.')
    ids = [q['question_id'] for q in row['questions']]
    if phase not in ids: raise StateStoreError('Citation recovery cannot replace whole scientific synthesis.')
    inputs,payload,first,second = failure_facts(view,invocation,phase)
    for q in ids[:ids.index(phase)]: staged.recovered_unit(view,invocation,inputs,q,{})
    for _,ref in view.references('model_calls'):
        c=view.read_object(ref); req=view.read_object(ObjectRef.parse(c['request_ref']))
        if req['operation_id'].startswith(invocation + ':model:') and c['phase'] in {'prepared','dispatched'}:
            raise StateStoreError('Citation recovery cannot overlap an unresolved request.')
    role=read_model_authorization(view)['roles']['scientific_reviewer']
    price=next(p for p in _config(view)['billing_policy']['pricing'] if p['base_url']==role['base_url'] and p['model']==role['identity']['model_id'])
    bound=role['request_input_token_bound']
    additional=_priced_microusd(bound,price['input_microusd_per_million_tokens'])+_priced_microusd(staged.UNIT_OUTPUT,price['output_microusd_per_million_tokens'])
    remaining={q:row['input_bounds'][q] for q in ids[ids.index(phase)+1:]+['final']}
    needed=cycle.round_cost(view,remaining)+additional
    budget=budget_evidence(view) if _budget is None else _budget
    return dict(schema_version=PREVIEW,source_state_ref=view.state_ref.as_dict(),invocation_id=invocation,phase=phase,
        round_ref=view.reference(cycle.ROUNDS,invocation).as_dict(),prepared_ref=base['prepared_ref'],dependencies=base['dependencies'],
        frozen_inputs_sha256=digest(inputs),source_call_ids=[first['call_id'],second['call_id']],
        source_call_refs=[view.reference('model_calls',c['call_id']).as_dict() for c in (first,second)],
        response_refs=[c['response_ref'] for c in (first,second)],original_payload_sha256=digest(payload),
        citation_contract=citation_paths(inputs,phase),input_bound=bound,additional_cost_upper_microusd=additional,
        remaining_round_cost_upper_microusd=needed,budget_evidence=budget,money=check_money(view,budget,needed),
        max_additional_requests=1,transport_replacements=0,reasoning_effort='low')


def validate(row):
    required={'schema_version','source_state_ref','invocation_id','phase','round_ref','prepared_ref','dependencies',
        'frozen_inputs_sha256','source_call_ids','source_call_refs','response_refs','original_payload_sha256',
        'citation_contract','input_bound','additional_cost_upper_microusd','remaining_round_cost_upper_microusd',
        'budget_evidence','money','max_additional_requests','transport_replacements','reasoning_effort','reason','created_at'}
    if (not isinstance(row,dict) or set(row)!=required or row['schema_version']!=SCHEMA
            or row['max_additional_requests']!=1 or row['transport_replacements']!=0 or row['reasoning_effort']!='low'
            or not isinstance(row['reason'],str) or not row['reason'].strip()):
        raise StateStoreError('Citation recovery contract differs.')
    StateRef.parse(row['source_state_ref'])
    for r in [row['round_ref'],row['prepared_ref'],*row['source_call_refs'],*row['response_refs']]: ObjectRef.parse(r)
    return row


CODEC=ObjectCodec('review_citation_recovery',SCHEMA,validate,'artifact_json')


def apply(store, report, *, reason, created_at):
    if report != preview(store.view(),report['invocation_id'],report['phase']):
        raise StateStoreError('Citation recovery preview is stale.')
    row=validate(dict(report,schema_version=SCHEMA,reason=reason,created_at=created_at))
    ref=store.put_object('review_citation_recovery',row)
    store.commit(StateRef.parse(report['source_state_ref']),CommitBatch(
        (StateUpdate(COLLECTION,key(row['invocation_id'],row['phase']),ref),),audit_refs=(ref,),reason='review_citation_recovery'))
    return dict(state_ref=store.head().as_dict(),recovery_ref=ref.as_dict(),additional_requests=1)


def validate_transition(view,batch):
    for u in batch.updates:
        if u.collection!=COLLECTION: continue
        row=validate(view.read_object(u.value))
        expected=preview(view,row['invocation_id'],row['phase'],_budget=row['budget_evidence'])
        if (len(batch.updates)!=1 or u.key!=key(row['invocation_id'],row['phase'])
                or row!=dict(expected,schema_version=SCHEMA,reason=row['reason'],created_at=row['created_at'])):
            raise StateStoreError('Citation recovery changed exact source, budget or failure.')
