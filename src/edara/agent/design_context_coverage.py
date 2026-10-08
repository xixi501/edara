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


def validate_batched_final(payload, *, source_ids, findings, unresolved_ids):
    """A source-complete dossier still needs a real, reasoned overall judgment."""
    coverage = payload.get('coverage')
    if (not isinstance(coverage, dict) or set(coverage) != {'checked_ids', 'unresolved_ids'}
            or not isinstance(coverage['checked_ids'], list)
            or len(coverage['checked_ids']) != len(source_ids)
            or any(coverage['checked_ids'].count(item) != 1 for item in source_ids)
            or not isinstance(coverage['unresolved_ids'], list)
            or any(not isinstance(item, str) for item in coverage['unresolved_ids'])
            or len(set(coverage['unresolved_ids'])) != len(coverage['unresolved_ids'])
            or not set(coverage['unresolved_ids']) <= set(source_ids)
            or not set(unresolved_ids) <= set(coverage['unresolved_ids'])):
        raise ModelOutputError('Final review omits original sources or hides an unresolved cross-source conflict.')
    if coverage['unresolved_ids'] and not payload['issues']:
        raise ModelOutputError('Unresolved coverage or cross-source conflicts cannot produce scientific acceptance.')
    dispositions = payload.get('finding_dispositions')
    if not isinstance(dispositions, list) or len(dispositions) != len(findings):
        raise ModelOutputError('Final review must explicitly address every previous scientific finding.')
    by_id = {row['finding_id']: row for row in findings}
    seen = set()
    for row in dispositions:
        if (not isinstance(row, dict) or set(row) != {'finding_id', 'status', 'issue_indexes', 'source_ids', 'reason'}
                or not isinstance(row['finding_id'], str) or row['finding_id'] not in by_id
                or row['finding_id'] in seen or not isinstance(row['status'], str) or row['status'] not in {'retained', 'resolved'}
                or not isinstance(row['reason'], str) or not row['reason'].strip()
                or not isinstance(row['source_ids'], list) or not row['source_ids']
                or any(not isinstance(v, str) for v in row['source_ids'])
                or len(set(row['source_ids'])) != len(row['source_ids'])
                or not set(row['source_ids']) <= set(source_ids)
                or not set(by_id[row['finding_id']]['source_ids']) <= set(row['source_ids'])
                or not isinstance(row['issue_indexes'], list)
                or any(type(i) is not int or not 0 <= i < len(payload['issues']) for i in row['issue_indexes'])
                or len(set(row['issue_indexes'])) != len(row['issue_indexes'])):
            raise ModelOutputError('Final scientific finding disposition lacks its original source or valid issue binding.')
        seen.add(row['finding_id'])
        if row['status'] == 'retained':
            original = by_id[row['finding_id']]
            def preserves_issue(issue):
                if original.get('legacy_finding'):
                    return issue['message'] == original['finding']['message']
                return issue == original['finding']
            if not row['issue_indexes'] or not any(preserves_issue(payload['issues'][i])
                    for i in row['issue_indexes']):
                raise ModelOutputError('Retained scientific finding must remain an actual final blocking issue.')
        elif row['issue_indexes']:
            raise ModelOutputError('Resolved scientific findings require explicit reasons, not retained issue indexes.')
