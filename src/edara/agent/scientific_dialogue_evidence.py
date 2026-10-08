"""Bind native evidence returns back to their original scientific discussion."""
from .store_v2 import ObjectRef, StateStoreError


def source_issues(view, record):
    """Author responses cite original issue IDs; they do not own new findings."""
    from .scientific_dialogue import RECORD, issue_id, validate_input
    if record.get('schema_version') != RECORD:
        raise StateStoreError('Scientific evidence target is not a dialogue record.')
    if record['capability'] != 'science.respond':
        return record['payload']['issues']
    if view is None:
        raise StateStoreError('Author evidence needs require their bound original review.')
    data = validate_input(view.get('research_artifacts', record['input_sha256']))
    review = view.read_object(ObjectRef.parse(data['review_ref']))
    known = {issue_id(issue): issue for issue in review['issues']}
    responses = record['payload']['responses']
    ids = [row['issue_id'] for row in responses]
    if len(ids) != len(set(ids)) or set(ids) != set(known):
        raise StateStoreError('Author evidence need changed its original issue identities.')
    return [known[key] for key in ids]


def returned_context(view, state):
    """Read only paired native returns targeted to this exact active discussion."""
    if state is None:
        return None
    from .preparation import artifact_sha256
    from .policy_evidence_need import modern
    from .task_control import research_request_parent_return
    from .evidence_need_context import materials, open_issues
    targets = {row[0].sha256 for row in state['active']}
    targets.update(artifact_sha256(state[key]) for key in ('definition', 'review'))
    rows = []
    refs = {ref.sha256: ref for collection in ('research_artifacts', 'evidence')
            for _, ref in view.references(collection)}
    for request_id, request_ref in view.references('research_requests'):
        request = view.read_object(request_ref)
        if not modern(request) or request['target_artifact_sha256'] not in targets:
            continue
        target_ref = refs.get(request['target_artifact_sha256'])
        if target_ref is None:
            raise StateStoreError('Scientific evidence request lost its bound dialogue target.')
        known = {row['issue_id'] for row in open_issues(view.read_object(target_ref),view=view)}
        focused = request['budget_scope'].get('focused_issue_ids')
        if focused is not None and (not focused or not set(focused) <= known):
            continue
        parent_ref = view.reference('research_request_parent_returns', request_id)
        if parent_ref is None:
            continue
        parent = view.read_object(parent_ref)
        result_ref = view.reference('research_request_results', parent['result_ref'])
        if result_ref is None:
            raise StateStoreError('Scientific evidence return lacks its paired native result.')
        result = view.read_object(result_ref)
        if parent != research_request_parent_return(request, result):
            raise StateStoreError('Scientific evidence return changed its parent obligation.')
        returned = {}
        for sha in set(result['material_refs'] + result['candidate_refs'] + result['evidence_refs']):
            ref = refs.get(sha)
            if ref is None:
                raise StateStoreError('Scientific evidence return lost its bound material.')
            for item in materials(view, ref):
                returned[item['ref']['sha256']] = item
        rows.append(dict(request_ref=request_ref.as_dict(), request=request,
            parent_return_ref=parent_ref.as_dict(), parent_return=parent,
            result_ref=result_ref.as_dict(), result=result,
            returned_materials=[returned[key] for key in sorted(returned)]))
    if not rows:
        return None
    return dict(schema_version='edara.scientific-dialogue-evidence-context/v1',
        chain_key=state['chain_key'], returns=sorted(rows, key=lambda r:r['request']['request_id']),
        instruction='These are source-bound retrieval results and unresolved limits, not scientific acceptance. '
            'The responsible author must decide whether to incorporate evidence, revise the claim or method, '
            'or report the remaining gap. Original findings and finite discussion counts remain in force; '
            'only a new independent Review can assess sufficiency.')


def return_ready(view, state):
    """A return is a revision opportunity, never a scientific pass or retry reset."""
    if state is None or state['last'] is None:
        return False
    record_ref, record = state['last'][:2]
    payload = record['payload']
    requested = (any(row['action'] == 'missing_evidence' for row in payload['responses'])
        if record['capability'] == 'science.respond' else payload['outcome'] == 'missing_evidence')
    if not requested:
        return False
    context = returned_context(view, state)
    return context is not None and any(
        row['request']['target_artifact_sha256'] == record_ref.sha256 for row in context['returns'])
