"""Whole-goal coverage attestation for the final, indivisible design review."""
from .store_v2 import digest
from .output_feedback import ModelOutputError


def goal_context(view):
    from .task_state import read_task_root
    root = read_task_root(view)
    items = [dict(kind='objective', text=root['objective'])]
    for _, ref in view.references('inputs'):
        value = view.read_object(ref)
        if value.get('schema_version') in {'edara.research-topic-input/v2', 'edara.research-topic-input/v3'}:
            for field in ('topic', 'intent'):
                items.append(dict(kind=field, text=value[field], source_ref=ref.as_dict()))
            # The full source is mandatory context, possibly independently
            # reviewed excerpts. Keep its own coverage identity even when its
            # subquestions were not copied into the short topic or intent.
            items.append(dict(kind='source_text', source_ref=ref.as_dict(),
                              text_sha256=digest(value['source_text'])))
    return [dict(item_id=digest(item), **item) for item in items]


def manifest(request):
    items = [dict(item_id=item['item_id'], kind=item['kind']) for item in request['research_goal']]
    # Each whole input is checked after all reading batches, including sources
    # and conflicting evidence. Partial design approvals cannot satisfy this.
    for field, value in sorted(request['inputs'].items()):
        if value is not None:
            items.append(dict(item_id=digest(dict(field=field, value=value)), kind=field))
    return items


def validate(payload, request):
    if 'research_goal' not in request:
        return
    expected = [item['item_id'] for item in manifest(request)]
    coverage = payload.get('coverage') if isinstance(payload, dict) else None
    if (not isinstance(coverage, dict) or set(coverage) != {'checked_ids', 'unresolved_ids'}
            or not isinstance(coverage['checked_ids'], list)
            or len(coverage['checked_ids']) != len(expected)
            or any(coverage['checked_ids'].count(item) != 1 for item in expected)
            or not isinstance(coverage['unresolved_ids'], list)
            or any(item not in expected for item in coverage['unresolved_ids'])
            or any(coverage['unresolved_ids'].count(item) != 1 for item in coverage['unresolved_ids'])):
        raise ModelOutputError('Joint review must explicitly assess every original goal and complete design input.')
    if coverage['unresolved_ids'] and not payload.get('issues'):
        raise ModelOutputError('Unresolved goal coverage or cross-batch conflicts require blocking review findings.')
