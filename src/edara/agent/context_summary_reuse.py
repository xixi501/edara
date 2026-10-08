"""Reuse only committed, independently checked excerpts of the exact same text."""
from .store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate, digest


def reusable_summary(view, plan, piece):
    from .context_management import pieces
    from .context_summary_coverage import review_plan
    for _, ref in view.references('context_summaries'):
        row = view.read_object(ref)
        if row['implementation'] not in {'reviewed-extractive-summary/v2', 'reviewed-sentence-summary/v1'}:
            continue
        original = view.read_object(ObjectRef.parse(row['plan_ref']))
        if (original['implementation'] != plan['implementation']
                or original['role'] != plan['role'] or original['budget'] != plan['budget']):
            continue
        source = pieces(original)[row['sequence']]
        fields = ('text_sha256', 'start', 'end', 'text', 'allowance')
        if any(source[key] != piece[key] for key in fields):
            continue
        if source['reading_context']['original_goal'] != piece['reading_context']['original_goal']:
            continue
        if review_plan(view, original)['budget'] != review_plan(view, plan)['budget']:
            continue
        if any(view.get('model_calls', row[key])['phase'] != 'committed'
               for key in ('call_id', 'coverage_call_id')):
            continue
        return ref
    return None


def records(view, plan_ref):
    from .context_management import (SUMMARY_SCHEMA, RESULT_SCHEMA, pieces, summaries,
                                     capsule, merged_prompt)
    from .research_memory import ContextBudgetExceeded
    plan = view.read_object(plan_ref)
    sequence = len(summaries(view, plan_ref))
    partitions = pieces(plan)
    source = reusable_summary(view, plan, partitions[sequence])
    if source is None:
        raise StateStoreError('Summary reuse lacks an exact committed, reviewed source.')
    original = view.read_object(source)
    summary = dict(schema_version=SUMMARY_SCHEMA, plan_ref=plan_ref.as_dict(), sequence=sequence,
        call_id=None, coverage_call_id=None, payload=original['payload'],
        model_identity=plan['budget']['model_identity'], implementation='reused-extractive-summary/v1',
        source_summary_ref=source.as_dict())
    status = 'in_progress'
    if sequence + 1 == len(partitions):
        try:
            capsule(view, plan, system=plan['system'],
                    prompt=merged_prompt(view, plan_ref, [*summaries(view, plan_ref), summary]))
            status = 'completed'
        except ContextBudgetExceeded:
            status = 'blocked'
    result = dict(schema_version=RESULT_SCHEMA, state_ref=view.state_ref.as_dict(),
        plan_ref=plan_ref.as_dict(), mode='reuse', status=status, sequence=sequence,
        call_id=None, diagnostic='Reuse the exact committed excerpt and its independent coverage review.')
    return summary, result


def execute(loop, turn, plan_ref):
    view = loop.store.view()
    summary, result = records(view, plan_ref)
    source_ref = ObjectRef.parse(summary['source_summary_ref'])
    summary_ref = loop.store.put_object('context_summary', summary)
    result_ref = loop.store.put_object('context_management', result)
    updates = [StateUpdate('context_summaries', plan_ref.sha256 + ':' + str(summary['sequence']), summary_ref),
               StateUpdate('context_management', result_ref.sha256, result_ref),
               StateUpdate('turn_outcomes', turn['turn_id'], result_ref)]
    if result['status'] == 'completed':
        updates.append(StateUpdate('context_resolutions', plan_ref.sha256, result_ref))
    return loop.store.commit(view.state_ref, CommitBatch(tuple(updates), reason='context_summary_reused',
                                                        audit_refs=(plan_ref, source_ref)))


def validate_transition(view, batch, plan_ref):
    from .context_management import management_routes
    if 'context.reuse' not in management_routes(view, plan_ref, view.read_object(plan_ref)):
        raise StateStoreError('Summary reuse is not the current source-bound route.')
    summary, result = records(view, plan_ref)
    summaries = [u for u in batch.updates if u.collection == 'context_summaries']
    results = [u for u in batch.updates if u.collection == 'context_management']
    outcomes = [u for u in batch.updates if u.collection == 'turn_outcomes']
    resolutions = [u for u in batch.updates if u.collection == 'context_resolutions']
    summary_updates = [u for u in batch.updates if u.collection == 'run_summaries']
    if (len(summaries) != 1 or len(results) != 1 or len(outcomes) != 1
            or view.read_object(summaries[0].value) != summary
            or summaries[0].key != plan_ref.sha256 + ':' + str(summary['sequence'])
            or view.read_object(results[0].value) != result or results[0].key != digest(result)
            or outcomes[0].value != results[0].value
            or len(resolutions) != int(result['status'] == 'completed')
            or any(u.key != plan_ref.sha256 or u.value != results[0].value for u in resolutions)
            or len(batch.updates) - len(summary_updates) != 3 + len(resolutions)):
        raise StateStoreError('Summary reuse must commit its exact source and outcome without new calls.')
    turn = view.get('turn_decisions', outcomes[0].key)
    if (turn is None or turn['selected_action']['action_type'] != 'context_management'
            or turn['selected_action']['capability_id'] != 'context.reuse'):
        raise StateStoreError('Summary reuse lacks its Policy decision.')
