"""Source-bound context and action identity for development evidence requests."""
from .store_v2 import StateRef, digest


def materials(view, target):
    """Keep complete referenced scientific objects, including multi-object opinions."""
    index = {ref.sha256: ref for collection in ('research_artifacts', 'evidence')
             for _, ref in view.references(collection)
             if ref.kind in {'research_artifact','research_text','evidence'}}
    ids = {key: ref for key, ref in view.references('evidence')}
    found = {}
    pending = [target]
    def references(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key not in {'source_state_ref', 'scope_state_ref'}:
                    yield from references(item)
        elif isinstance(value, list):
            for item in value:
                yield from references(item)
        elif isinstance(value, str):
            ref = index.get(value) or ids.get(value)
            if ref is not None:
                yield ref
    while pending:
        ref = pending.pop()
        if ref.sha256 in found:
            continue
        value = view.read_blob(ref).decode('utf-8') if ref.kind == 'research_text' else view.read_object(ref)
        found[ref.sha256] = dict(ref=ref.as_dict(), content=value)
        pending.extend(references(value))
    return [found[key] for key in sorted(found)]


def facts(view):
    """Actual retrieved/read/reviewed source facts, excluding query wording."""
    from .execution_state import read_skill_executions
    result = set()
    source_steps = {'literature.search', 'literature.pdf.parse', 'literature.passage.rank',
                    'literature.atom.review', 'evidence.statement.extract', 'evidence.relation.review'}
    for execution in read_skill_executions(view):
        if execution['skill_invocation']['capability_id'] not in source_steps:
            continue
        for sha in execution['skill_result']['output_artifact_sha256']:
            ref = view.reference('research_artifacts', sha)
            if ref is None or ref.kind != 'research_artifact':
                continue
            value = view.read_object(ref)
            result.update(source_facts(value, lambda sha: view.get('research_artifacts', sha)))
    return sorted(result)


def source_facts(value, read):
    """Identify retrieved sources and reviewed relations, never receipt IDs or prose."""
    schema = value.get('schema_version', '')
    result = set()
    if schema == 'edara.literature-search-receipt/v2':
        for row in value['candidates']:
            result.add(digest({k: row[k] for k in ('doi','arxiv_id','openalex_id') if row.get(k)}))
    elif schema == 'edara.parsed-paper/v1' and value['status'] == 'parsed':
        result.add(digest(dict(read_document=value['document_text_sha256'])))
    elif schema == 'edara.passage-selection/v1':
        for chunk in value['selected_chunk_ids']:
            result.add(digest(dict(read_chunk=chunk, index=value['chunk_index_sha256'])))
    elif schema == 'edara.evidence-statement/v1':
        result.add(digest({k:value[k] for k in ('document_text_sha256','char_start','char_end','quote_sha256')}))
    elif schema == 'edara.evidence-relation/v2':
        statement = read(value['statement_sha256'])
        if statement is not None:
            result.add(digest(dict(source=sorted(source_facts(statement,read)),
                relation={k:v for k,v in value.items() if k in
                    {'target_atom_id','requested_need','relation','status'} or type(v) is bool})))
    return result


def open_issues(value, *, view=None):
    from .scientific_dialogue import issue_id, RECORD, RECORD_V2
    schema=value.get('schema_version','')
    if schema in {RECORD, RECORD_V2}:
        from .scientific_dialogue_evidence import source_issues
        issues=source_issues(view,value)
    elif schema in {'edara.scientific-feasibility-review/v1','edara.scientific-feasibility-review/v2','edara.scientific-definition/v1'}:
        issues=value.get('issues',value.get('source_diagnostics',[]))
    else:
        return [i for i in value.get('issues',[]) if i.get('status')=='open']
    return [dict(i,issue_id=issue_id(i),status='open') for i in issues]


def binding(view, ref, focused_ids):
    from .research_work_policy import effective
    from .scientific_action_progress import scientific_material
    from .task_control import active_direction
    target = view.read_object(ref)
    obligations = [{k: issue[k] for k in ('rule_id','failure_class','owner_path','target_paths','evidence_ids')
                    if k in issue} for issue in open_issues(target,view=view) if issue['issue_id'] in focused_ids]
    if target.get('schema_version') in {'edara.scientific-dialogue-record/v1','edara.scientific-dialogue-record/v2','edara.scientific-feasibility-review/v1','edara.scientific-feasibility-review/v2','edara.scientific-definition/v1'}:
        obligations=[{k:i[k] for k in ('code','owner','source','path')} for i in open_issues(target,view=view) if i['issue_id'] in focused_ids]
    return dict(work_policy=effective(view), focused_issue_ids=sorted(focused_ids),
        source_bindings=[row['ref'] for row in materials(view, ref)],
        action_signature=digest(dict(direction=active_direction(view)['direction_id'], action='literature_evidence',
            obligations=sorted(obligations,key=digest),
            target=scientific_material(target) if not obligations else None, source_facts=facts(view))))


def repeated(view, binding):
    from .policy_evidence_need import developing
    for key, ref in view.references('research_requests'):
        request = view.read_object(ref)
        if (developing(request) and request['budget_scope']['action_signature'] == binding['action_signature']
                and view.reference('research_request_parent_returns', key) is not None):
            return True
    return False


def model_system(store, prepared, system):
    """All model consumers receive the same original materials through the invocation binding."""
    if prepared is None:
        return system
    view = store.view(StateRef.parse(prepared['invocation']['source_state_ref']))
    context = bound_context(view, prepared)
    if context is None:
        return system
    from .contracts import canonical_json_bytes
    return system + CONTEXT_MARKER + canonical_json_bytes(context).decode()


CONTEXT_MARKER = '\nEvidence request source context (original opinions remain open until independent Review):\n'


def bound_context(view, prepared):
    from .policy_evidence_need import developing
    invocation = prepared['invocation']
    sha = invocation['inputs'].get('research_request_sha256')
    from .research_workspace_v2 import ResearchArtifactReadView
    from .task_control import research_request_for_lineage
    if sha:
        request = ResearchArtifactReadView(view).read_json(sha)
    else:
        if not any(developing(view.read_object(ref)) for _,ref in view.references('research_requests')):
            return None
        inherited = research_request_for_lineage(view, invocation['plan_node_id'])
        request = None if inherited is None else {k:v for k,v in inherited.items() if k != 'request_sha256'}
    if not developing(request):
        return None
    from .store_v2 import ObjectRef
    from .execution_state import read_skill_executions
    attempts = []
    for execution in read_skill_executions(view):
        call = execution['skill_invocation']
        if view.version_sequence('executions', call['invocation_id']) > invocation['source_state_ref']['sequence']:
            continue
        prior = research_request_for_lineage(view, call['plan_node_id'])
        if prior is not None and prior['direction_id'] == request['direction_id']:
            attempts.append(dict(invocation=call, result=execution['skill_result']))
    def read(ref):
        parsed = ObjectRef.parse(ref)
        return view.read_blob(parsed).decode('utf-8') if parsed.kind == 'research_text' else view.read_object(parsed)
    return dict(request=request, original_materials=[dict(ref=ref,content=read(ref))
        for ref in request['budget_scope']['source_bindings']], prior_attempts=attempts,
        scientific_obligation_rule='Distinguish a hypothesis this experiment is meant to test from a prerequisite required to conduct or interpret it. '
            'Identify which original obligation is at stake, retain contrary evidence and limitations, and leave resolution to independent Review.')


def audit_context(view, prepared, messages, *, payload=None):
    import json
    from .store_v2 import StateStoreError
    expected = bound_context(view, prepared)
    if expected is None:
        return
    if payload is not None:
        if payload.get('state', {}).get('evidence_request_context') != expected:
            raise StateStoreError('Decision selection omits its complete bound evidence request context.')
        return
    try:
        actual = json.loads(messages[0]['content'].split(CONTEXT_MARKER, 1)[1])
    except (IndexError, ValueError) as error:
        raise StateStoreError('Evidence request omits its bound source context.') from error
    if actual != expected:
        raise StateStoreError('Evidence request source context differs from its fixed original materials and attempts.')


def workspace_context(workspace, invocation):
    """Use the same invocation snapshot in actual selection and historical audit."""
    if hasattr(workspace, 'store'):
        view = workspace.store.view(StateRef.parse(invocation['source_state_ref']))
    else:
        view = workspace.bound_view
    return bound_context(view, dict(invocation=invocation))


def returned_materials(view, request, output_refs):
    from .execution_state import read_skill_executions
    from .task_control import research_request_for_lineage
    refs = {ref.sha256:ref for ref in output_refs if ref.kind == 'research_artifact'}
    for execution in read_skill_executions(view):
        owner = research_request_for_lineage(view, execution['skill_invocation']['plan_node_id'])
        if owner is None or owner['request_id'] != request['request_id']:
            continue
        for sha in execution['skill_result']['output_artifact_sha256']:
            ref = view.reference('research_artifacts', sha)
            if ref is not None:
                refs[sha] = ref
    candidates = [sha for sha, ref in refs.items() if 'candidate' in ref.object_schema]
    return sorted(refs), sorted(candidates)
