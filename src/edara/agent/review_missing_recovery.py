"""Exact-phase low delivery after a complete reasoning-only repair."""
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError
from .skill_contracts import canonical_sha256 as digest

SCHEMA = 'edara.review-reasoning-recovery/v2'
PREVIEW = 'edara.review-reasoning-recovery-preview/v2'


def source_calls(view, invocation, phase):
    from . import proposal_review_staged as staged
    from .proposal_review_v3 import saved_full_inputs
    frozen = saved_full_inputs(view, invocation)
    first = staged.saved_call(view, invocation, phase, 'default')
    second = staged.saved_call(view, invocation, phase, 'repair')
    if not all(c and c['phase'] in {'received','committed'} and c['response_ref'] for c in (first,second)):
        raise StateStoreError('Missing recovery requires two durable responses.')
    units = {}
    for q in staged.readable.questions(frozen):
        if q['question_id'] == phase: break
        units[q['question_id']] = staged.recovered_unit(view,invocation,frozen,q['question_id'],{})
    categories = [staged.classify(view,c,frozen,phase,units)[0] for c in (first,second)]
    if categories[0] not in {'truncated','format_invalid'} or categories[1] != 'final_missing':
        raise StateStoreError('Missing recovery requires an invalid first answer and a complete reasoning-only repair.')
    return first, second, categories


def eligible(view, invocation, phase, row):
    if phase != row['source_phase']: return False
    try:
        first, second, categories = source_calls(view,invocation,phase)
        return ([c['call_id'] for c in (first,second)] == row['source_call_ids'] and
            [c['response_ref'] for c in (first,second)] == row['response_refs'] and categories == row['source_categories'])
    except StateStoreError:
        return False


def preview(view, invocation, phase, *, _budget=None):
    from . import review_cycle as cycle, proposal_review_staged as staged
    from .review_reasoning_recovery import current
    from .proposal_review_v3 import saved_full_inputs
    from .work_continuation import budget_evidence, check_money
    control = view.get('run_control','current')
    if (not control or control['status'] != 'paused' or current(view,invocation)
            or view.references('subject_calls') or view.reference('executions',invocation)):
        raise StateStoreError('Missing recovery requires an ungranted paused round and zero Subject.')
    row = view.get(cycle.ROUNDS,invocation); base = cycle.round_facts(view,invocation)
    if not row or any(row[k] != base[k] for k in base):
        raise StateStoreError('Missing recovery lost its frozen materials or dependencies.')
    ids = [q['question_id'] for q in row['questions']] + ['final']
    if phase not in ids: raise StateStoreError('Unknown source phase.')
    first, second, categories = source_calls(view,invocation,phase)
    allowed = {first['call_id'],second['call_id']}
    for _,ref in view.references('model_calls'):
        call = view.read_object(ref); request = view.read_object(ObjectRef.parse(call['request_ref']))
        operation = request['operation_id']
        if not operation.startswith(invocation + ':model:'): continue
        if call['phase'] in {'prepared','dispatched'}:
            raise StateStoreError('Missing recovery cannot overlap an unresolved request.')
        if operation.startswith(staged.operation(invocation,phase,'')) and call['call_id'] not in allowed:
            raise StateStoreError('Source phase already has another recovery attempt.')
    frozen = saved_full_inputs(view,invocation)
    source_cost = cycle.round_cost(view,{phase:row['input_bounds'][phase]}) // 4
    needed = source_cost + cycle.round_cost(view,{q:row['input_bounds'][q] for q in ids[ids.index(phase)+1:]})
    budget = budget_evidence(view) if _budget is None else _budget
    return dict(schema_version=PREVIEW,source_state_ref=view.state_ref.as_dict(),invocation_id=invocation,
        source_phase=phase,remaining_phases=[phase],round_ref=view.reference(cycle.ROUNDS,invocation).as_dict(),
        prepared_ref=base['prepared_ref'],dependencies=base['dependencies'],frozen_inputs_sha256=digest(frozen),
        source_call_ids=[first['call_id'],second['call_id']],response_refs=[first['response_ref'],second['response_ref']],
        source_categories=categories,additional_source_cost_upper_microusd=source_cost,
        remaining_round_cost_upper_microusd=needed,budget_evidence=budget,money=check_money(view,budget,needed),
        max_low_requests_per_phase=1,transport_replacements=0,reasoning_effort='low')


def validate(row):
    fields={'schema_version','source_state_ref','invocation_id','source_phase','remaining_phases','round_ref',
        'prepared_ref','dependencies','frozen_inputs_sha256','source_call_ids','response_refs','source_categories',
        'additional_source_cost_upper_microusd','remaining_round_cost_upper_microusd','budget_evidence','money',
        'max_low_requests_per_phase','transport_replacements','reasoning_effort','reason','created_at'}
    if (not isinstance(row,dict) or set(row)!=fields or row['schema_version']!=SCHEMA
            or row['remaining_phases']!=[row['source_phase']] or row['max_low_requests_per_phase']!=1
            or row['transport_replacements']!=0 or row['reasoning_effort']!='low'
            or row['source_categories'] not in [['truncated','final_missing'],['format_invalid','final_missing']]
            or len(row['source_call_ids'])!=2 or len(set(row['source_call_ids']))!=2 or len(row['response_refs'])!=2
            or not isinstance(row['reason'],str) or not row['reason'].strip()):
        raise StateStoreError('Missing recovery contract differs.')
    StateRef.parse(row['source_state_ref'])
    for ref in [row['round_ref'],row['prepared_ref'],*row['response_refs']]: ObjectRef.parse(ref)
    return row


CODEC = ObjectCodec('review_reasoning_recovery',SCHEMA,validate,'artifact_json')
