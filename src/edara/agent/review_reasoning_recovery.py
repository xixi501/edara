"""Prospective same-round recovery for completed reasoning-only truncation."""
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate
from .skill_contracts import canonical_sha256 as digest

SCHEMA = 'edara.review-reasoning-recovery/v1'
PREVIEW = 'edara.review-reasoning-recovery-preview/v1'
COLLECTION = 'review_reasoning_recoveries'
VARIANT = 'reasoning_low'


def current(view, invocation):
    return view.get(COLLECTION, invocation)


def response_is_reasoning_truncated(response):
    choices = response.get('choices', [])
    if len(choices) != 1 or choices[0].get('finish_reason') != 'length': return False
    message = choices[0].get('message', {})
    final, reasoning = message.get('content'), message.get('reasoning_content')
    return (final is None or isinstance(final, str) and not final.strip()) and isinstance(reasoning, str) and bool(reasoning.strip())


def reasoning_truncated(view, call):
    from .model_transport import read_provider_delivery
    if not call or call['phase'] not in {'received','committed'} or not call['response_ref']: return False
    req = view.read_object(ObjectRef.parse(call['request_ref']))
    response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=req['model_identity']['model_id'],usage=call['usage'],view=view)
    return response_is_reasoning_truncated(response)


def eligible(view, invocation, phase):
    from . import proposal_review_staged as staged
    row = current(view, invocation)
    if not row or phase not in row['remaining_phases']: return False
    if row.get('schema_version') == 'edara.review-reasoning-recovery/v2':
        from .review_missing_recovery import eligible as missing_eligible
        return missing_eligible(view,invocation,phase,row)
    first = staged.saved_call(view,invocation,phase,'default')
    if not reasoning_truncated(view, first): return False
    second = staged.saved_call(view,invocation,phase,'repair')
    if phase == row['source_phase']:
        return (reasoning_truncated(view, second) and
            [c['response_ref'] for c in (first,second)] == row['response_refs'])
    # A prospective phase switches strategy instead of buying an unchanged repair.
    return second is None


def after(view, invocation, phase, variant):
    row = current(view,invocation)
    if not row or not eligible(view,invocation,phase): return None
    if variant == ('repair' if phase == row['source_phase'] else 'default'): return VARIANT
    return None


def feedback(view, invocation, phase):
    if not eligible(view,invocation,phase): raise StateStoreError('Reasoning recovery lacks its exact completed failure.')
    if current(view,invocation).get('schema_version') == 'edara.review-reasoning-recovery/v2':
        return dict(category='final_missing_after_repair',instruction='The completed repair supplied private reasoning but no final answer. Return the required formal evaluation with source citations. Preserve every scientific blocker; do not reproduce private reasoning or supplied materials.')
    return dict(category='reasoning_only_truncated',instruction='The preceding response exhausted its output in private reasoning and delivered no final answer. Return the complete required formal evaluation and source citations. Keep all scientific blockers and strict review requirements; do not reproduce private reasoning or the supplied materials.')


def preview(view, invocation, phase, proof_call_id, *, _budget=None):
    from . import review_cycle as cycle, proposal_review_staged as staged
    from .proposal_review_v3 import saved_full_inputs
    from .work_continuation import budget_evidence, check_money
    control=view.get('run_control','current')
    if (not control or control['status']!='paused' or current(view,invocation)
            or view.references('subject_calls') or view.reference('executions',invocation)):
        raise StateStoreError('Reasoning recovery needs an ungranted paused round with zero Subject.')
    row=view.get(cycle.ROUNDS,invocation);base=cycle.round_facts(view,invocation)
    if not row or any(row[k]!=base[k] for k in base): raise StateStoreError('Reasoning recovery lost its frozen materials or dependencies.')
    ids=[q['question_id'] for q in row['questions']]+['final']
    if phase not in ids: raise StateStoreError('Unknown source phase.')
    first=staged.saved_call(view,invocation,phase,'default');second=staged.saved_call(view,invocation,phase,'repair')
    if not all(reasoning_truncated(view,c) for c in (first,second)):
        raise StateStoreError('Reasoning recovery needs two durable reasoning-only truncations.')
    frozen=saved_full_inputs(view,invocation)
    for q in ids[:ids.index(phase)]: staged.recovered_unit(view,invocation,frozen,q,{})
    proof=view.get('model_calls',proof_call_id)
    if not proof: raise StateStoreError('Missing same-reviewer low delivery evidence.')
    req=view.read_object(ObjectRef.parse(proof['request_ref']));spec=cycle.for_operation(view,req['operation_id'])
    if (not spec or spec['round']['invocation_id']!=invocation or spec['phase'] not in ids[:ids.index(phase)]
            or req['parameters']['request_options'].get('reasoning_effort')!='low'
            or staged.classify(view,proof,frozen,spec['phase'],{})[0]!='answer'):
        raise StateStoreError('Low evidence must be a valid earlier phase of this exact independent review.')
    for _,ref in view.references('model_calls'):
        c=view.read_object(ref);r=view.read_object(ObjectRef.parse(c['request_ref']))
        if r['operation_id'].startswith(invocation+':model:') and c['phase'] in {'prepared','dispatched'}:
            raise StateStoreError('Reasoning policy cannot overlap an unresolved request.')
    remaining=ids[ids.index(phase):]
    # Source adds just one low request. Later phases fit the original conservative
    # four-request bound, including final synthesis and its allowed recoveries.
    source_cost=cycle.round_cost(view,{phase:row['input_bounds'][phase]})//4
    needed=source_cost+cycle.round_cost(view,{q:row['input_bounds'][q] for q in remaining[1:]})
    budget=budget_evidence(view) if _budget is None else _budget
    return dict(schema_version=PREVIEW,source_state_ref=view.state_ref.as_dict(),invocation_id=invocation,
        source_phase=phase,remaining_phases=remaining,round_ref=view.reference(cycle.ROUNDS,invocation).as_dict(),
        prepared_ref=base['prepared_ref'],dependencies=base['dependencies'],frozen_inputs_sha256=digest(frozen),
        source_call_ids=[first['call_id'],second['call_id']],response_refs=[first['response_ref'],second['response_ref']],
        proof_call_id=proof_call_id,proof_call_ref=view.reference('model_calls',proof_call_id).as_dict(),
        proof_response_ref=proof['response_ref'],additional_source_cost_upper_microusd=source_cost,
        remaining_round_cost_upper_microusd=needed,budget_evidence=budget,money=check_money(view,budget,needed),
        max_low_requests_per_phase=1,transport_replacements=0,reasoning_effort='low')


def validate(row):
    if isinstance(row,dict) and row.get('schema_version') == 'edara.review-reasoning-recovery/v2':
        from .review_missing_recovery import validate as validate_missing
        return validate_missing(row)
    fields={'schema_version','source_state_ref','invocation_id','source_phase','remaining_phases','round_ref',
        'prepared_ref','dependencies','frozen_inputs_sha256','source_call_ids','response_refs','proof_call_id',
        'proof_call_ref','proof_response_ref','additional_source_cost_upper_microusd','remaining_round_cost_upper_microusd',
        'budget_evidence','money','max_low_requests_per_phase','transport_replacements','reasoning_effort','reason','created_at'}
    if (not isinstance(row,dict) or set(row)!=fields or row['schema_version']!=SCHEMA
            or row['max_low_requests_per_phase']!=1 or row['transport_replacements']!=0 or row['reasoning_effort']!='low'
            or not isinstance(row['reason'],str) or not row['reason'].strip()):
        raise StateStoreError('Reasoning recovery contract differs.')
    StateRef.parse(row['source_state_ref'])
    for r in [row['round_ref'],row['prepared_ref'],row['proof_call_ref'],row['proof_response_ref'],*row['response_refs']]:ObjectRef.parse(r)
    return row


CODEC=ObjectCodec('review_reasoning_recovery',SCHEMA,validate,'artifact_json')


def apply(store, report, *, reason, created_at):
    from . import review_missing_recovery as missing
    is_missing = report.get('schema_version') == missing.PREVIEW
    expected = (missing.preview(store.view(),report['invocation_id'],report['source_phase']) if is_missing else
        preview(store.view(),report['invocation_id'],report['source_phase'],report['proof_call_id']))
    if report!=expected:
        raise StateStoreError('Reasoning recovery preview is stale.')
    row=validate(dict(report,schema_version=missing.SCHEMA if is_missing else SCHEMA,reason=reason,created_at=created_at))
    ref=store.put_object('review_reasoning_recovery',row)
    store.commit(StateRef.parse(report['source_state_ref']),CommitBatch((StateUpdate(COLLECTION,row['invocation_id'],ref),),audit_refs=(ref,),reason='review_reasoning_recovery'))
    return dict(state_ref=store.head().as_dict(),recovery_ref=ref.as_dict())


def validate_transition(view,batch):
    for u in batch.updates:
        if u.collection!=COLLECTION:continue
        row=validate(view.read_object(u.value))
        from . import review_missing_recovery as missing
        is_missing = row['schema_version'] == missing.SCHEMA
        expected=(missing.preview(view,row['invocation_id'],row['source_phase'],_budget=row['budget_evidence']) if is_missing else
            preview(view,row['invocation_id'],row['source_phase'],row['proof_call_id'],_budget=row['budget_evidence']))
        if (len(batch.updates)!=1 or u.key!=row['invocation_id']
                or row!=dict(expected,schema_version=row['schema_version'],reason=row['reason'],created_at=row['created_at'])):
            raise StateStoreError('Reasoning policy changed sources, failure evidence or complete funding.')
