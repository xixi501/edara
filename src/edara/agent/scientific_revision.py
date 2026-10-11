"""Route source-bound early scientific findings through native author revisions."""
import json
from .store_v2 import ObjectRef, StateRef, StateStoreError, StateUpdate, CommitBatch, digest
from .preparation import artifact_sha256
SCHEMA='edara.research-revision-request/v6'
MIXED_SCHEMA='edara.research-revision-request/v7'
SOURCE_SCHEMA='edara.research-revision-request/v8'


def mixed_budget_revision(issues):
    owners={i['owner'] for i in issues}
    return 'budget' in owners and 'engineering' not in owners and bool(
        owners & {'hypothesis','method','analysis','evidence'})


def revision_schema(issues):
    if mixed_budget_revision(issues):return MIXED_SCHEMA
    if any(i['owner'] in {'engineering','budget'} for i in issues):return None
    return SCHEMA


def dialogue_revision_issues(discussion, initial_issues):
    """Keep the latest located Reviewer responsibility on these exact sources."""
    for _, record, *_ in reversed(discussion['active']):
        if record['capability'] != 'science.respond':
            return record['payload']['issues'] or initial_issues
    return initial_issues


def findings(view):
    from .scientific_authority import enabled
    if not enabled(view):return []
    from .preparation_resources import active_designs
    from .scientific_feasibility import sources_for, records
    from .scientific_definition import diagnostics
    result=[]
    for ref,node,method in active_designs(view):
        if not method['schema_version'].startswith('edara.method-design/'):continue
        sources=sources_for(view,ref);found=records(view,sources)
        if 'science.define' not in found:continue
        definition,call,data=found['science.define']
        issues=diagnostics(definition,{k:view.read_object(ObjectRef.parse(r)) for k,r in sources.items()})
        record=definition
        if not issues:
            reviewed=found.get('science.review')
            if reviewed is None or reviewed[0]['definition_sha256']!=artifact_sha256(definition):continue
            record=reviewed[0];issues=record['issues']
            from .scientific_dialogue import current,revision_ready
            discussion=current(view,sources,definition,record)
            if discussion is not None:
                from .scientific_dialogue_evidence import return_ready
                if not (revision_ready(discussion) or return_ready(view,discussion)):continue
                if discussion['last']:
                    record=discussion['last'][1]
                    issues=(dialogue_revision_issues(discussion,issues) if record['capability']=='science.respond'
                        else record['payload']['issues'])
        if issues:
            result.append((sources,view.reference('research_artifacts',artifact_sha256(record)),issues))
    from .scientific_preflight import findings as preflight_findings
    result.extend(preflight_findings(view))
    return result


def author_target(view,sources,owner):
    """A deterministic selected hypothesis returns to its actual model author."""
    sha=sources['hypothesis' if owner=='hypothesis' else 'method']['sha256']
    from .research_history import execution_provenance
    rows=execution_provenance(view)
    if owner=='hypothesis':
        selections=[r for r in rows if r['execution_status']=='completed'
            and r['capability_id']=='proposal.hypothesis.select'
            and r['output_bindings'].get('selected_candidate_sha256')==sha]
        if len(selections)==1:
            selected = selections[0]
            if 'comparison_sha256' in selected['output_bindings']:
                comparison = view.get('research_artifacts', selected['output_bindings']['comparison_sha256'])
                sha = next(a['candidate_sha256'] for a in comparison['assessments']
                           if a['candidate_id'] == comparison['selected_candidate_id'])
            else:
                sha=selected['input_versions']['candidate_sha256'][0]
    return sha


def build(view,record_sha,*,created_at,schema=None):
    from .research_revision import preview,active_requests,validate_request
    rows=[r for r in findings(view) if r[1].sha256==record_sha]
    if len(rows)!=1:raise StateStoreError('Scientific revision requires current source-bound findings.')
    sources,ref,issues=rows[0]
    from .scientific_dialogue import enabled as dialogue_enabled
    allowed=revision_schema(issues)
    schema=(SOURCE_SCHEMA if allowed is not None and dialogue_enabled(view) else allowed) if schema is None else schema
    if (schema is None or schema not in {SCHEMA,MIXED_SCHEMA,SOURCE_SCHEMA}
            or (schema==SCHEMA and any(i['owner'] in {'engineering','budget'} for i in issues))
            or (schema==MIXED_SCHEMA and not mixed_budget_revision(issues))
            or (schema==SOURCE_SCHEMA and allowed is None)):
        raise StateStoreError('Capability and budget gaps require their own stop, not scientific rewriting.')
    owner=('hypothesis' if any(i['owner']=='hypothesis' for i in issues) else
           'method' if any(i['owner'] in {'method','evidence'} for i in issues) else 'analysis')
    target=(sources['experiment']['sha256'] if 'experiment' in sources and owner=='analysis'
            else author_target(view,sources,owner))
    instructions=('Resolve the following early scientific findings through the responsible upstream author. '
        'Preserve the original research question, parent obligations, old reviews and fees. '
        'If the present hypothesis or method cannot answer the question, propose a substantively different candidate within the original goal, '
        'rather than repeating local edits; use the original author and native impact graph, never renamed recovery identities. '
        'Changing a method must update the affected hypothesis and downstream analysis through the native dependency graph. '
        'Do not substitute a disclaimer, invent missing evidence, change truth/seed/threshold by engineering, or treat this as final Review. '
        'Policy may obtain evidence instead of making an unsupported scientific claim. Formal diagnostics: '
        +json.dumps(issues,ensure_ascii=False,sort_keys=True))
    if schema==MIXED_SCHEMA or schema==SOURCE_SCHEMA and mixed_budget_revision(issues):
        instructions+=(' Budget findings remain unresolved constraints, not permission to spend or to change funding. '
            'Revise the independently identified scientific defects within the current allocation, or propose a feasible alternative within the original goal. '
            'Do not declare a budget finding resolved by rewording it; current schedule, allocation and full-segment admission must be checked again. '
            'No preparation, collection or approval is authorized by this revision request.')
    if schema==SOURCE_SCHEMA:
        from .scientific_dialogue import current
        discussion=current(view,sources) if 'experiment' not in sources else None
        if discussion and discussion['last']:
            instructions+=' Source-bound author/Reviewer exchange: '+json.dumps(dict(ref=discussion['last'][0].as_dict(),record=discussion['last'][1]),ensure_ascii=False,sort_keys=True)
            from .scientific_dialogue_evidence import returned_context
            returned=returned_context(view,discussion)
            if returned:instructions+=' Returned evidence and unresolved limits (not scientific approval): '+json.dumps(returned,ensure_ascii=False,sort_keys=True)
    report=preview(view,target,instructions)
    pending=active_requests(view)
    if len(pending)>1:raise StateStoreError('Scientific revision has ambiguous unresolved parents.')
    parent=pending[0] if pending else None
    body=dict(schema_version=schema,source_state_ref=view.state_ref.as_dict(),
        target_ref=report['target_ref'],execution_ref=report['execution_ref'],instructions=instructions,
        created_at=created_at,origin=dict(kind='scientific_feasibility',record_ref=ref.as_dict(),sources=sources),
        parent_ref=None if parent is None else view.reference('revision_requests',parent['request_id']).as_dict())
    return validate_request(dict(body,request_id='revision-'+digest(body)))


def reconcile(store,*,created_at):
    from .turn_state import pending_turn
    view=store.view()
    if pending_turn(view) is not None:return False
    from .preparation_revision import _safe_model_boundary
    current=findings(view)
    if not current:return False
    prior={view.read_object(r)['origin']['record_ref']['sha256']
        for _,r in view.references('revision_requests') if r.object_schema in {SCHEMA,MIXED_SCHEMA,SOURCE_SCHEMA}}
    for _,ref,issues in current:
        if ref.sha256 in prior or revision_schema(issues) is None:continue
        # Only new work needs a settled boundary; no-ops must not mask recovery.
        _safe_model_boundary(view)
        value=build(view,ref.sha256,created_at=created_at)
        record=store.put_object('revision_request',value)
        store.commit(view.state_ref,CommitBatch((StateUpdate('revision_requests',value['request_id'],record),),
            audit_refs=(record,),reason='scientific_feasibility_revision_requested'))
        return True
    return False


def validate_transition(view,batch,update):
    from .turn_state import pending_turn
    from .preparation_revision import _safe_model_boundary
    _safe_model_boundary(view)
    if len(batch.updates)!=1 or pending_turn(view) is not None or batch.terminal:
        raise StateStoreError('Scientific revision requires a settled native decision boundary.')
    value=view.read_object(update.value)
    if (view.reference('revision_requests',update.key) is not None
            or value!=build(view,value['origin']['record_ref']['sha256'],created_at=value['created_at'],schema=value['schema_version'])
            or update.key!=value['request_id']):
        raise StateStoreError('Scientific revision differs from its current native findings.')
    if any(view.read_object(r).get('origin',{}).get('record_ref')==value['origin']['record_ref']
           for _,r in view.references('revision_requests')):
        raise StateStoreError('Scientific findings already have a revision obligation.')
