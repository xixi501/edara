"""Preparation dependencies derived from exact scientific inputs and native receipts."""
from .preparation import artifact_sha256
from .store_v2 import ObjectRef, StateStoreError, digest
from .preparation import SPEC, RECEIPT, validate_spec, validate_receipt
from .preparation_authority import current

# These stages refer to the material being authored, not to permission to collect.
CONSUMERS = {'proposal.experiment.design':'analysis','proposal.experiment.minimum.design':'experiment_design',
    'proposal.execution_card.compile':'collection','proposal.design.review':'collection',
    'analysis.primary.generate':'analysis','analysis.independent.generate':'analysis'}
STAGES={'experiment_design':0,'analysis':1,'collection':2}


class PreparationBlocked(StateStoreError):
    reason_code='preparation_required'
    def __init__(self, blockers):
        self.blockers=blockers
        super().__init__('Preparation dependencies are not satisfied: '+str(blockers))


def artifact(view, sha):
    ref=view.reference('research_artifacts',sha) or view.reference('inputs',sha)
    if ref is None:
        refs=[r for _,r in view.references('inputs') if r.sha256==sha]
        ref=refs[0] if len(refs)==1 else None
    if ref is None: raise StateStoreError('Preparation scientific source is not committed.')
    return ref,view.read_object(ref)


def methods(view, inputs):
    """Traverse only explicit typed design links, never arbitrary model text."""
    result={};seen=set();pending=[]
    for key in ('method_sha256','experiment_plan_sha256','execution_card_sha256'):
        if inputs.get(key) and inputs[key]!='0'*64: pending.append(inputs[key])
    while pending:
        sha=pending.pop()
        if sha in seen: continue
        seen.add(sha);ref,value=artifact(view,sha)
        schema=value.get('schema_version','')
        if schema.startswith('edara.method-design/'):
            result[sha]=(ref,value)
        elif schema.startswith(('edara.minimum-experiment-plan/','edara.experiment-plan/','edara.execution-card/')):
            if not schema.startswith('edara.execution-card/'):result[sha]=(ref,value)
            for key in ('method_sha256','experiment_plan_sha256'):
                if value.get(key): pending.append(value[key])
    return list(result.values())


def verified_receipt(view, source_ref, requirement):
    for _,execution_ref in reversed(view.references('executions')):
        execution=view.read_object(execution_ref)
        from .execution_state import read_skill_execution
        row=read_skill_execution(view,execution_ref)
        call,result=row['skill_invocation'],row['skill_result']
        if (call['capability_id']!='preparation.verify' or result['status']!='completed'
                or result['outputs'].get('passed') is not True): continue
        try:
            _,spec=artifact(view,result['outputs']['spec_sha256']);validate_spec(spec)
            _,receipt=artifact(view,result['outputs']['record_sha256']);validate_receipt(receipt)
        except (KeyError,StateStoreError):
            continue
        if (spec['source_ref']!=source_ref.as_dict() or spec['requirement']!=requirement
                or receipt['spec_sha256']!=artifact_sha256(spec) or not receipt['passed']): continue
        # An authorization or input change invalidates reuse; unchanged unrelated
        # ledger activity does not.
        valid=True
        for path,bound in spec['resource_refs'].items():
            collection,key=path.split('/',1)
            if view.reference(collection,key)!=ObjectRef.parse(bound): valid=False;break
        if valid: return receipt
    return None


def blockers(view, capability, inputs, *, stage=None):
    from .resource_discovery import effective as discovery_enabled
    if capability in {'proposal.method.design','proposal.design.revise'} and discovery_enabled(view) is not None:
        from .resource_selection import completion
        try:completion(view)
        except StateStoreError:
            return [dict(reason='resource_discovery_unresolved',next_condition='Complete the source-bound discovery and independent preparation obligation before authoring the Method.')]
    from .scientific_feasibility import blockers as scientific_blockers
    scientific=scientific_blockers(view,capability,inputs)
    if scientific:return scientific
    if current(view) is None: return []
    if capability.startswith('preparation.'):
        _,spec=artifact(view,inputs['spec_sha256'])
        from .preparation_revision import operator_blocked
        if operator_blocked(view, spec['source_ref']):
            return [dict(reason='preparation_operator_revision_required', source_ref=spec['source_ref'],
                next_condition='The original author must resolve the diagnosed acceptance contract before preparation.')]
        result=[]
        for path,bound in spec['resource_refs'].items():
            collection,key=path.split('/',1)
            if view.reference(collection,key)!=ObjectRef.parse(bound):
                result.append(dict(reason='preparation_resource_changed',resource=path,
                    next_condition='Replan from the current resource declaration, grant and verification.'))
        from .preparation_resources import active_designs
        if not any(ref.as_dict()==spec['source_ref'] for ref,_,_ in active_designs(view)):
            result.append(dict(reason='preparation_source_superseded',source_ref=spec['source_ref'],
                next_condition='Only the current scientific design may schedule its preparation.'))
        return result
    stage=stage or CONSUMERS.get(capability)
    if stage is None: return []
    result=[]
    for ref,method in methods(view,inputs):
        from .prepared_subject_data import effective as prepared_data, validate_method
        if prepared_data(view) is not None and method['schema_version'] == 'edara.method-design/v3':
            validate_method(method)
        from .preparation_revision import operator_blocked
        if operator_blocked(view, ref.as_dict()):
            result.append(dict(reason='preparation_operator_revision_required', source_ref=ref.as_dict(),
                next_condition='Resolve the source-bound preparation diagnosis through the original author.'))
            continue
        if method['schema_version'] not in {'edara.method-design/v3','edara.experiment-plan/v2','edara.minimum-experiment-plan/v3'}:
            result.append(dict(reason='preparation_contract_missing',source_ref=ref.as_dict(),
                next_condition='The original scientific author must explicitly declare preparation requirements, including [] if none.'))
            continue
        for r in method['preparation_requirements']:
            if STAGES[r['required_before']]>STAGES[stage]: continue
            if verified_receipt(view,ref,r) is None:
                result.append(dict(reason='preparation_unverified',source_ref=ref.as_dict(),
                    requirement_id=r['requirement_id'],required_before=r['required_before'],
                    next_condition='Policy selects source-bound preparation or a formal scientific revision.'))
    return result


def admit(view, capability, inputs, *, stage=None):
    missing=blockers(view,capability,inputs,stage=stage)
    if missing: raise PreparationBlocked(missing)


def pending_blockers(view):
    """Prepared invocations are included: resume cannot skip dependency admission."""
    if current(view) is None: return []
    result=[]
    for key,ref in view.references('skill_invocations'):
        if view.reference('executions',key) is not None: continue
        call=view.read_object(ref)['invocation']
        missing=blockers(view,call['capability_id'],call['inputs'])
        if missing: result.append(dict(invocation_id=key,prepared_ref=ref.as_dict(),blockers=missing))
    return result


def admit_model_request(view, request):
    from .scientific_admission import admit_request
    admit_request(view,request)
    from .scientific_authority import enabled as science_enabled
    if current(view) is None and not science_enabled(view): return
    operation=request['operation_id']
    matches=[view.read_object(ref)['invocation'] for key,ref in view.references('skill_invocations')
        if operation==key or operation.startswith(key+':')]
    if len(matches)>1: raise StateStoreError('Model operation has ambiguous preparation ownership.')
    if matches:
        call=matches[0]
        from .preparation_holds import held_invocations
        if call['invocation_id'] in held_invocations(view):
            raise PreparationBlocked([dict(reason='prepared_work_held',invocation_id=call['invocation_id'],
                next_condition='Native scientific revision must establish a new current material binding.')])
        admit(view,call['capability_id'],call['inputs'])


def node_blockers(context, node):
    """Gate ready candidates from typed, active dependency outputs."""
    view = context.store.view
    if node['capability_id'] in {'proposal.method.design','proposal.design.revise'}:
        blocked=blockers(view,node['capability_id'],{})
        if blocked:return blocked
    from .scientific_authority import enabled as science_enabled
    if current(view) is None and not science_enabled(view):return []
    if node['capability_id'].startswith('preparation.'):
        from .preparation_selection import COLLECTION
        record=view.get(COLLECTION,node['node_id'])
        if record is None:return []
        return blockers(view,node['capability_id'],dict(spec_sha256=artifact_sha256(record['spec'])))
    if node['capability_id'] not in CONSUMERS:return []
    selection=view.get('revision_selections',node['node_id'])
    if selection is not None:
        request=view.get('revision_requests',selection['request_id'])
        if request.get('consumer',{}).get('schema_version')=='edara.preparation-author-consumer/v1':
            return blockers(view,node['capability_id'],request['consumer']['inputs'])
    from .preparation_holds import held_invocations
    for key in held_invocations(view):
        call = view.get('skill_invocations', key)['invocation']
        if call['plan_node_id'] == node['node_id']:
            return [dict(reason='prepared_work_held', invocation_id=key)]
    from .proposal_capability_routing import ProposalDesignCoordinator,REVISION_CONTINUATION_PREFIX
    if node['node_id'].startswith(REVISION_CONTINUATION_PREFIX):
        bound=ProposalDesignCoordinator(context).bound_revision_artifacts(head=context.head,plan=context.plan,node=node)
        return blockers(view,node['capability_id'],bound)
    from .research_capability_routing import outputs_by_node
    outputs = outputs_by_node(context.store)
    nodes = {n['node_id']: n for n in context.plan['nodes']}
    pending = list(node['dependencies']); seen = set(); result = []
    while pending:
        key = pending.pop()
        if key in seen: continue
        seen.add(key)
        parent = nodes[key]
        if parent['state'] in {'superseded', 'invalidated'}: continue
        bindings = outputs.get(key, {})
        if any(bindings.get(k) for k in ('method_sha256','experiment_plan_sha256','execution_card_sha256')):
            result.extend(blockers(view,node['capability_id'],bindings))
        pending.extend(parent['dependencies'])
    return result
