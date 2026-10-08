"""Use existing execution preflight before spending on whole scientific Review."""
from .store_v2 import ObjectRef


def report(view,experiment):
    from .execution_preflight import execution_preflight,frozen_subject_config
    from .experiment_commitment import commitment_for_inputs
    from .effective_budget import budget_arguments
    value=execution_preflight(experiment,subject_config=frozen_subject_config(view),
        experiment_commitment=commitment_for_inputs(view,experiment),**budget_arguments(view,experiment))
    result = []
    for issue in value['issues']:
        if issue.get('blocks') not in {'design','collection'}:continue
        kind=issue['kind']
        owner=('budget' if any(k in kind for k in ('allocation','budget','call_limit')) else
               'engineering' if kind=='analysis_capability_gap' else 'analysis')
        path=('/subject_api' if kind in {'unresolved_prompt_parameters','subject_port_unavailable',
            'subject_output_exceeds_port_limit'} or owner=='budget' else '/analysis_plan')
        result.append(dict(code='execution_preflight_'+kind,owner=owner,source='experiment',
            path=path,message=str(issue)))
    from .scientific_feasibility import sources_for,records,preparation_source_issues
    from .scientific_definition import diagnostics
    from .preparation_planning import artifact
    sources=sources_for(view,artifact(view,experiment['method_sha256'])[0])
    definition=records(view,sources).get('science.define')
    if definition is not None:
        result.extend(diagnostics(definition[0],dict(
            {k:view.read_object(ObjectRef.parse(r)) for k,r in sources.items()},experiment=experiment)))
    from .preparation import artifact_sha256
    ref=artifact(view,artifact_sha256(experiment))[0]
    result.extend(i for i in preparation_source_issues(view,ref) if i['code']=='preparation_definition_not_reviewed')
    return result


def findings(view):
    from .preparation_resources import active_designs
    from .scientific_feasibility import issues_for,sources_for
    from .preparation_planning import artifact
    result=[]
    for ref,node,value in active_designs(view):
        if not value.get('method_sha256'):continue
        method=artifact(view,value['method_sha256'])[0]
        sources=sources_for(view,method)
        if issues_for(view,sources):continue
        issues=report(view,value)
        if issues:result.append((dict(sources,experiment=ref.as_dict()),ref,issues))
    return result



def repair_material(view,invocation):
    # A completed experiment can be repaired without manufacturing a Review.
    # The original is a source, and only the deterministically affected fields
    # are re-authored; the remaining scientific fields are copied unchanged.
    from .scientific_authority import enabled
    from .research_revision import invocation_request,SCIENTIFIC_SCHEMAS
    from .store_v2 import StateRef,StateStoreError
    source=view.at(StateRef.parse(invocation['source_state_ref']))
    if not enabled(source) or invocation['capability_id']!='proposal.experiment.design':return None
    request=invocation_request(view,invocation['invocation_id'])
    if request is None or request['schema_version'] not in SCIENTIFIC_SCHEMAS:return None
    origin=request['origin']
    if origin['record_ref']!=origin['sources'].get('experiment') or request['target_ref']!=origin['record_ref']:
        return None
    original=source.read_object(ObjectRef.parse(request['target_ref']))
    issues=report(source,original)
    if not issues or any(i['owner']!='analysis' for i in issues):
        raise StateStoreError('Experiment field repair lacks current author-owned preflight diagnostics.')
    fields=set()
    for issue in issues:
        if issue['path'].startswith('/analysis_plan') or issue['path'].startswith('/measurements'):
            fields.update({'analysis_plan','measurements'})
        elif issue['path'].startswith('/subject_api'):
            fields.add('subject_api')
        else:
            raise StateStoreError('Preflight diagnostic requires an upstream scientific revision, not guessed field ownership.')
    return dict(source_ref=request['target_ref'],experiment=original,diagnostics=issues,
                fields=sorted(fields))
