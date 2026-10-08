"""One explicit-schema correction after a delivered same-round reasoning_low answer."""
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .skill_contracts import canonical_sha256 as digest

SCHEMA = 'edara.review-formal-recovery/v1'
PREVIEW = 'edara.review-formal-recovery-preview/v1'
COLLECTION = 'review_formal_recoveries'
VARIANT = 'formal_repair'
FEEDBACK_CAPACITY = 65536


def current(view, invocation):
    return view.get(COLLECTION, invocation)


def output_schema(inputs, phase):
    from . import proposal_review_readable as readable
    from .proposal_review_v3 import PROPOSAL_REVIEW_RULES
    def obj(properties):
        return dict(type='object',properties=properties,required=list(properties),additionalProperties=False)
    def array(item):return dict(type='array',items=item)
    text=dict(type='string',minLength=1)
    refs=array(text);indexes=array(dict(type='integer',minimum=0))
    ids=[q['question_id'] for q in readable.questions(inputs)] if phase=='final' else [phase]
    assessment=obj(dict(question_id=dict(enum=ids),status=dict(enum=['no_blocker','blocking']),
        conclusion=text,source_refs=refs,issue_indexes=indexes))
    issue=obj(dict(rule_id=dict(enum=sorted(PROPOSAL_REVIEW_RULES)),evidence_ids=array(text),message=text))
    def disposition(source):
        return obj(dict(finding_id=text,status=dict(enum=['retained','resolved']),issue_indexes=indexes,**{source:refs},reason=text))
    properties=dict(issues=array(issue),finding_dispositions=array(disposition('source_ids')))
    if phase=='final':properties.update(assessments=array(assessment),stage_dispositions=array(disposition('source_refs')))
    else:properties['assessment']=assessment
    return obj(properties)


def diagnostics(payload, inputs, phase, error):
    schema=output_schema(inputs,phase);result=[dict(path='/',message=error)]
    def keys(row,shape,path):
        if isinstance(row,dict):
            missing=sorted(set(shape['required'])-set(row));extra=sorted(set(row)-set(shape['properties']))
            if missing or extra:result.append(dict(path=path,missing_keys=missing,unexpected_keys=extra))
    keys(payload,schema,'/')
    rows=payload.get('assessments',[]) if phase=='final' else [payload.get('assessment')]
    shape=schema['properties']['assessments']['items'] if phase=='final' else schema['properties']['assessment']
    if isinstance(rows,list):
        for i,row in enumerate(rows):
            path='/assessments/'+str(i) if phase=='final' else '/assessment'
            keys(row,shape,path)
            if isinstance(row,dict) and isinstance(row.get('issue_indexes'),list) and row.get('status') in {'blocking','no_blocker'}:
                if (row['status']=='blocking')!=bool(row['issue_indexes']):
                    result.append(dict(path=path,message='Status and linked blocking issues disagree. Reviewer must decide the scientific status from original evidence; no automatic label or issue correction is allowed.'))
    return result


def failure_facts(view, invocation, phase):
    from . import review_reasoning_recovery as rr, proposal_review_staged as staged
    from .proposal_review_v3 import saved_full_inputs
    policy=rr.current(view,invocation)
    if policy and policy.get('schema_version')=='edara.review-reasoning-recovery/v2':
        raise StateStoreError('Empty-repair low is terminal; no further formal correction is authorized.')
    if not rr.eligible(view,invocation,phase):raise StateStoreError('Formal correction needs the existing exact reasoning strategy.')
    call=staged.saved_call(view,invocation,phase,rr.VARIANT)
    if not call or call['phase'] not in {'received','committed'} or not call['response_ref']:
        raise StateStoreError('Formal correction needs a durable completed low response.')
    inputs=saved_full_inputs(view,invocation)
    units={q['question_id']:staged.recovered_unit(view,invocation,inputs,q['question_id'],{}) for q in staged.readable.questions(inputs)} if phase=='final' else {}
    category,payload,error=staged.classify(view,call,inputs,phase,units)
    if category!='format_invalid' or not isinstance(payload,dict) or not payload:
        raise StateStoreError('Formal correction only admits a delivered JSON answer failing the strict contract.')
    return inputs,payload,call,error


def eligible(view, invocation, phase):
    row=current(view,invocation)
    if not row or phase not in row['remaining_phases']:return False
    try:inputs,payload,call,error=failure_facts(view,invocation,phase)
    except StateStoreError:return False
    return digest(inputs)==row['frozen_inputs_sha256'] and (phase!=row['source_phase'] or call['response_ref']==row['response_ref'])


def after(view, invocation, phase, variant, category):
    if variant=='reasoning_low' and category=='format_invalid' and eligible(view,invocation,phase):return VARIANT
    return None


def feedback(view, invocation, phase):
    if not eligible(view,invocation,phase):raise StateStoreError('Formal correction lacks its exact frozen failure.')
    inputs,payload,call,error=failure_facts(view,invocation,phase)
    return dict(category='delivered_formal_contract_invalid',original_formal_answer=payload,
        output_json_schema=output_schema(inputs,phase),diagnostics=diagnostics(payload,inputs,phase,error),
        instruction='Return a complete formal answer with exactly the schema fields, no private reasoning or material reproduction. '
        'source_refs are actual JSON pointers in the original materials; include the question required_source and a concrete field within it. '
        'required_source and source_field are not assessment output keys. Schema is necessary, not sufficient: all original scientific validators still apply. '
        'Resolve status versus issue_indexes inconsistencies yourself using the original evidence. Retain actual blockers; distinguish explicitly disclosed limitations with scientific justification. '
        'Do not force approval or rejection, invent references, or remove a scientific issue merely to satisfy the format.')


def preview(view, invocation, phase, *, _budget=None):
    from . import review_cycle as cycle, proposal_review_staged as staged, review_reasoning_recovery as rr
    from .work_continuation import budget_evidence,check_money
    from .model_budget_state import read_model_authorization
    control=view.get('run_control','current')
    if not control or control['status']!='paused' or current(view,invocation) or view.references('subject_calls') or view.reference('executions',invocation):
        raise StateStoreError('Formal recovery requires an ungranted paused round with zero Subject.')
    row=view.get(cycle.ROUNDS,invocation);base=cycle.round_facts(view,invocation)
    if not row or any(row[k]!=base[k] for k in base):raise StateStoreError('Formal recovery lost its frozen round or dependencies.')
    ids=[q['question_id'] for q in row['questions']]+['final']
    if phase not in ids:raise StateStoreError('Unknown formal recovery phase.')
    inputs,payload,call,error=failure_facts(view,invocation,phase)
    for q in ids[:ids.index(phase)]:staged.recovered_unit(view,invocation,inputs,q,{})
    for _,ref in view.references('model_calls'):
        c=view.read_object(ref);req=view.read_object(ObjectRef.parse(c['request_ref']))
        if req['operation_id'].startswith(invocation+':model:') and c['phase'] in {'prepared','dispatched'}:
            raise StateStoreError('Formal recovery cannot overlap an unresolved request.')
    remaining=ids[ids.index(phase):]
    maximum=read_model_authorization(view)['roles']['scientific_reviewer']['request_input_token_bound']
    bounds={q:min(maximum,row['input_bounds'][q]+FEEDBACK_CAPACITY) for q in remaining}
    source_cost=cycle.round_cost(view,{phase:bounds[phase]})//4
    # Future default permits one transport replacement; reasoning_low and its
    # schema correction permit none: at most three base envelopes + one feedback envelope.
    needed=source_cost+sum(3*(cycle.round_cost(view,{q:row['input_bounds'][q]})//4)+cycle.round_cost(view,{q:bounds[q]})//4 for q in remaining[1:])
    budget=budget_evidence(view) if _budget is None else _budget
    return dict(schema_version=PREVIEW,source_state_ref=view.state_ref.as_dict(),invocation_id=invocation,source_phase=phase,
        remaining_phases=remaining,input_bounds=bounds,round_ref=view.reference(cycle.ROUNDS,invocation).as_dict(),
        reasoning_recovery_ref=view.reference(rr.COLLECTION,invocation).as_dict(),prepared_ref=base['prepared_ref'],dependencies=base['dependencies'],
        frozen_inputs_sha256=digest(inputs),source_call_id=call['call_id'],response_ref=call['response_ref'],original_payload_sha256=digest(payload),
        additional_source_cost_upper_microusd=source_cost,remaining_round_cost_upper_microusd=needed,
        budget_evidence=budget,money=check_money(view,budget,needed),max_formal_requests_per_phase=1,transport_replacements=0,reasoning_effort='low')


def validate(row):
    fields={'schema_version','source_state_ref','invocation_id','source_phase','remaining_phases','input_bounds','round_ref',
        'reasoning_recovery_ref','prepared_ref','dependencies','frozen_inputs_sha256','source_call_id','response_ref','original_payload_sha256',
        'additional_source_cost_upper_microusd','remaining_round_cost_upper_microusd','budget_evidence','money',
        'max_formal_requests_per_phase','transport_replacements','reasoning_effort','reason','created_at'}
    if not isinstance(row,dict) or set(row)!=fields or row['schema_version']!=SCHEMA or row['max_formal_requests_per_phase']!=1 or row['transport_replacements']!=0 or row['reasoning_effort']!='low' or not isinstance(row['reason'],str) or not row['reason'].strip():
        raise StateStoreError('Formal recovery contract differs.')
    StateRef.parse(row['source_state_ref'])
    for k in ('round_ref','reasoning_recovery_ref','prepared_ref','response_ref'):ObjectRef.parse(row[k])
    return row


CODEC=ObjectCodec('review_formal_recovery',SCHEMA,validate,'artifact_json')


def apply(store, report, *, reason, created_at):
    if report!=preview(store.view(),report['invocation_id'],report['source_phase']):raise StateStoreError('Formal recovery preview is stale.')
    row=validate(dict(report,schema_version=SCHEMA,reason=reason,created_at=created_at))
    ref=store.put_object('review_formal_recovery',row)
    store.commit(StateRef.parse(report['source_state_ref']),CommitBatch((StateUpdate(COLLECTION,row['invocation_id'],ref),),audit_refs=(ref,),reason='review_formal_recovery'))
    return dict(state_ref=store.head().as_dict(),recovery_ref=ref.as_dict())


def validate_transition(view,batch):
    for u in batch.updates:
        if u.collection!=COLLECTION:continue
        row=validate(view.read_object(u.value))
        expected=preview(view,row['invocation_id'],row['source_phase'],_budget=row['budget_evidence'])
        if len(batch.updates)!=1 or u.key!=row['invocation_id'] or row!=dict(expected,schema_version=SCHEMA,reason=row['reason'],created_at=row['created_at']):
            raise StateStoreError('Formal policy changed its sources, strict failure or complete funding.')
