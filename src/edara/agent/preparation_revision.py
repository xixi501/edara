"""Author-owned completion of missing structured preparation declarations."""
from .store_v2 import ObjectRef, StateStoreError, CommitBatch, StateUpdate, digest
SCHEMA = 'edara.research-revision-request/v4'
OPERATOR_SCHEMA = 'edara.research-revision-request/v5'
INSTRUCTIONS = ('Complete the current scientific design preparation contract. Explicitly declare all required precomputed '
    'materials with full scientific rules, inputs, environment, independent acceptance criteria, stages and '
    'visibility. Return preparation_requirements=[] only if no preparation is needed. Do not infer missing '
    'scientific parameters from implementation defaults. You may instead revise the scientific design using '
    'verified authorized resources. This is contract completion, not scientific rejection or permission to collect.')


def failed_preparation(view, source_ref):
    from .execution_state import read_skill_execution
    from .preparation_workspace import enabled,unresolved_failures
    unresolved=unresolved_failures(view,source_ref)
    failures=[]
    for _, ref in view.references('executions'):
        row=read_skill_execution(view,ref);call,result=row['skill_invocation'],row['skill_result']
        if not call['capability_id'].startswith('preparation.') or result['status']!='completed':
            continue
        if result['outputs'].get('passed') is not False:continue
        spec=view.get('research_artifacts',result['outputs']['spec_sha256'])
        if enabled(spec) and call['invocation_id'] not in unresolved:continue
        if spec['source_ref']==source_ref.as_dict():
            failures.append((call['source_state_ref']['sequence'], ref, view.get('research_artifacts',result['outputs']['record_sha256'])))
    return max(failures,key=lambda row:row[0])[1:] if failures else None


def targets(view):
    from .preparation_authority import current
    if current(view) is None:return []
    from .preparation_resources import active_designs
    prior={view.read_object(ref)['target_ref']['sha256'] for _,ref in view.references('revision_requests')
           if ref.object_schema==SCHEMA}
    result=[]
    for ref,node,design in active_designs(view):
        # Resource engineering sources have their own bounded discovery/version
        # loop and the existing two implementation revisions, not a Method author.
        if design['schema_version']=='edara.resource-preparation-requirement/v1':continue
        if ref.sha256 in prior:continue
        if design.get('method_sha256'):
            from .preparation_planning import blockers
            if blockers(view,'proposal.experiment.design',{'method_sha256':design['method_sha256']}):
                continue
        if (design['schema_version'] in {'edara.method-design/v3','edara.experiment-plan/v2','edara.minimum-experiment-plan/v3'}
                and failed_preparation(view,ref) is None and not resource_gaps(view,ref)):continue
        result.append((ref,node))
    return result


def build(view,target,*,created_at):
    from .research_revision import preview,node_request,validate_request
    rows=[row for row in targets(view) if row[0].sha256==target]
    if len(rows)!=1:raise StateStoreError('Preparation contract revision requires an active scientific design with an unmet preparation obligation.')
    ref,node=rows[0]
    failure=failed_preparation(view,ref)
    instructions=INSTRUCTIONS
    activation=view.reference('preparation_authorization','current')
    if activation is None:
        from .task_state import read_task_root
        activation=ObjectRef.parse(read_task_root(view)['config_capsule'])
    origin=dict(kind='preparation_contract',activation_ref=activation.as_dict())
    if failure is not None:
        failure_ref,record=failure
        origin.update(kind='preparation_validation',failure_execution_ref=failure_ref.as_dict())
        # Cross-model diagnostics contain only the formal review or deterministic
        # checks. Program text, raw transport and reasoning are not propagated.
        import json
        facts={k:record[k] for k in ('approved','issues','passed','checks') if k in record}
        if 'checks' in record.get('details',{}):
            facts['checks']=record['details']['checks']
        instructions=('The preparation did not pass its formal review or independent verification. '
            'Revise the scientific rules, preparation design or acceptance definition using the cited facts. '
            'Do not claim validation or change the result. A delivery failure alone is not scientific rejection. '
            'Retain unchanged scientific inputs; renaming does not permit another exhausted strategy. '
            +INSTRUCTIONS+' Formal facts: '+json.dumps(facts,sort_keys=True))
    consumer=author_consumer(view,ref,node)
    gaps=resource_gaps(view,ref)
    if failure is None and gaps:
        import json
        origin.update(kind='preparation_resource',request_refs=[r.as_dict() for r,_ in gaps])
        instructions=('The declared preparation cannot currently use the requested resources. '
            'Evaluate the actually available and authorized resources; retain scientifically necessary requirements '
            'or propose a justified alternative and state its scientific impact. Do not treat unknown resources as '
            'authorized, and do not claim missing materials exist. '+INSTRUCTIONS+
            ' Actual unresolved requests: '+json.dumps([row for _,row in gaps],sort_keys=True))
    report=preview(view,target,instructions) if consumer is None else dict(execution_ref=consumer['producer_execution_ref'])
    parent=node_request(view,node['node_id'])
    body=dict(schema_version=SCHEMA,source_state_ref=view.state_ref.as_dict(),target_ref=ref.as_dict(),
        execution_ref=report['execution_ref'],instructions=instructions,created_at=created_at,
        origin=origin,
        parent_ref=None if parent is None else view.reference('revision_requests',parent['request_id']).as_dict())
    if consumer is not None:body['consumer']=consumer
    return validate_request(dict(body,request_id='revision-'+digest(body)))


def reconcile(store,*,created_at):
    from .turn_state import pending_turn
    if pending_turn(store.view()) is not None:return False
    rows=targets(store.view())
    if not rows:return False
    value=build(store.view(),rows[0][0].sha256,created_at=created_at)
    ref=store.put_object('revision_request',value)
    store.commit(store.head(),CommitBatch((StateUpdate('revision_requests',value['request_id'],ref),),
        audit_refs=(ref,),reason='preparation_contract_completion_requested'))
    return True


def validate_transition(view,batch,update):
    if len(batch.updates)!=1 or batch.terminal:
        raise StateStoreError('Contract completion may only append its revision request.')
    from .turn_state import pending_turn
    from .model_recovery import active_calls
    from .preparation_holds import held_invocations
    if pending_turn(view) is not None:raise StateStoreError('Contract completion requires a safe decision boundary.')
    held=held_invocations(view)
    for _,call in active_calls(view):
        request=view.read_object(ObjectRef.parse(call['request_ref']))
        if call['phase']=='committed':continue
        if call['phase']=='dispatched' or not any(request['operation_id'].startswith(key+':') for key in held):
            raise StateStoreError('Unresolved unrelated model work blocks contract completion.')
    value=view.read_object(update.value)
    if value!=build(view,value['target_ref']['sha256'],created_at=value['created_at']) or update.key!=value['request_id']:
        raise StateStoreError('Contract completion revision has no matching source obligation.')


CONSUMER='edara.preparation-author-consumer/v1'


def validate_consumer(value):
    from .resources import exact
    exact(value,{'schema_version','capability_id','producer_execution_ref','continuation_node_id',
        'target_ref','dependencies','inputs','output_name'},'Preparation author consumer')
    if value['schema_version']!=CONSUMER or value['capability_id'] not in {
            'proposal.method.design','proposal.experiment.design'}:
        raise StateStoreError('Preparation author consumer is not a registered design author.')
    ObjectRef.parse(value['producer_execution_ref']);ObjectRef.parse(value['target_ref'])
    if not isinstance(value['inputs'],dict) or not isinstance(value['dependencies'],list):
        raise StateStoreError('Preparation author requires exact scientific inputs and dependencies.')
    return value


def author_consumer(view,ref,node):
    """Use the native linked continuation's current scientific artifacts.

    The original Review is historical context, never fabricated or rebound to
    the new design. Subsequent scientific Review remains independently required.
    """
    from .proposal_capability_routing import ProposalDesignCoordinator,REVISION_CONTINUATION_PREFIX
    if not node['node_id'].startswith(REVISION_CONTINUATION_PREFIX):return None
    from .native_routing import native_routing_context
    from .execution_state import read_skill_executions
    context=native_routing_context(view);router=ProposalDesignCoordinator(context)
    bound=router.bound_revision_artifacts(head=context.head,plan=context.plan,node=node)
    attempt=router.bound_attempt(head=context.head,
        digest=node['node_id'].removeprefix(REVISION_CONTINUATION_PREFIX),capability='proposal.design.revise')
    executions=read_skill_executions(view)
    producers=[e for e in executions if e['skill_invocation']['plan_node_id']==attempt['plan_node_id']
        and e['skill_result']['status']=='completed'
        and e['skill_result']['outputs'].get('revision_sha256')==bound['revision_sha256']]
    if len(producers)!=1:raise StateStoreError('Preparation author lacks its exact current linked producer.')
    producer=producers[0];candidate=view.get('research_artifacts',bound['candidate_sha256'])
    if ref.sha256==bound['method_sha256']:
        selected_set=bound.get('hypothesis_set_sha256')
        if selected_set is None:
            source=ancestral_author(executions,producer,'proposal.method.design',
                'method_sha256','revised_method_sha256')
            selected_set=source['skill_invocation']['inputs']['hypothesis_set_sha256']
        capability='proposal.method.design';output='method_sha256'
        inputs=dict(candidate_sha256=bound['candidate_sha256'],
            evidence_view_sha256=candidate['evidence_view_sha256'],hypothesis_set_sha256=selected_set)
    elif ref.sha256==bound['experiment_plan_sha256']:
        capability='proposal.experiment.design';output='experiment_plan_sha256'
        # Preserve the last actual experiment's frozen scope and commitment;
        # changing material does not enlarge its authorized observation budget.
        source=ancestral_author(executions,producer,capability,
            'experiment_plan_sha256','revised_experiment_sha256')
        inputs=dict(source['skill_invocation']['inputs'],
            candidate_sha256=bound['candidate_sha256'],method_sha256=bound['method_sha256'],
            evidence_view_sha256=candidate['evidence_view_sha256'])
    else:raise StateStoreError('Preparation author target is outside current linked materials.')
    return validate_consumer(dict(schema_version=CONSUMER,capability_id=capability,
        producer_execution_ref=view.reference('executions',producer['skill_invocation']['invocation_id']).as_dict(),
        continuation_node_id=node['node_id'],target_ref=ref.as_dict(),dependencies=list(node['dependencies']),
        inputs=inputs,output_name=output))


def consumer_inputs(view,request,node):
    from .plan_state import read_plan
    consumer=validate_consumer(request['consumer'])
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    owner=nodes.get(consumer['continuation_node_id'])
    if (owner is None or owner['state'] not in {'pending','ready','verified'}
            or author_consumer(view,ObjectRef.parse(request['target_ref']),owner)!=consumer
            or node['capability_id']!=consumer['capability_id'] or node['dependencies']!=consumer['dependencies']):
        raise StateStoreError('Preparation author materials changed after selection.')
    return dict(consumer['inputs'])


def consumer_outcome(view,request,execution_ref,execution):
    from .execution_state import read_skill_executions
    from .research_impact import revision_impact
    from .plan_state import read_plan
    consumer=validate_consumer(request['consumer'])
    call,result=execution['skill_invocation'],execution['skill_result']
    if call['capability_id']!=consumer['capability_id'] or call['inputs']!=consumer['inputs']:return None
    output=result['outputs'].get(consumer['output_name'])
    if output not in result['output_artifact_sha256']:return None
    target=request['target_ref']['sha256']
    replacements={} if output==target else {target:output}
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    impact=revision_impact(read_skill_executions(view),nodes,replacements,
        replaced_nodes=[consumer['continuation_node_id']],view=view)
    return dict(schema_version='edara.research-revision-outcome/v1',request_id=request['request_id'],
        execution_ref=execution_ref.as_dict(),replacements=replacements,impact=impact)


def resource_gaps(view,source_ref):
    from . import resources
    result=[]
    for key,ref in view.references('resource_requests'):
        request=resources.get(view,'resource_requests',key)
        if (source_ref.as_dict() in request['source_refs']
                and request['status'] in {'open','answered','validating','declined'}):
            result.append((ref,request))
    return result


def ancestral_author(executions,producer,capability,input_name,linked_output):
    """Follow exact immutable material edges, including repeated linked revisions."""
    sha=producer['skill_invocation']['inputs'][input_name]
    seen=set()
    while sha not in seen:
        seen.add(sha)
        sources=[e for e in executions if e['skill_result']['status']=='completed'
            and ((e['skill_invocation']['capability_id']==capability
                    and e['skill_result']['outputs'].get(input_name)==sha)
                or (e['skill_invocation']['capability_id']=='proposal.design.revise'
                    and e['skill_result']['outputs'].get(linked_output)==sha))]
        if len(sources)!=1:
            raise StateStoreError('Current linked material lacks an unambiguous ancestral author.')
        source=sources[0]
        if source['skill_invocation']['capability_id']==capability:return source
        sha=source['skill_invocation']['inputs'][input_name]
    raise StateStoreError('Linked scientific ancestry contains a cycle.')


def permits_linked_method(workspace,call):
    """A bound revision may continue its revised candidate without inventing a selection."""
    from .research_revision import node_request
    from .plan_state import read_plan
    store=getattr(workspace,'store',None)
    if store is None:return False
    view=store.view();request=node_request(view,call['plan_node_id'])
    if request is None or request.get('consumer',{}).get('schema_version')!=CONSUMER:return False
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    return (call['capability_id']=='proposal.method.design'
        and consumer_inputs(view,request,nodes[call['plan_node_id']])==call['inputs'])


def operator_blocked(view, source_ref):
    """A diagnosed old contract cannot become valid merely by closing its child."""
    return any(ref.object_schema == OPERATOR_SCHEMA and
        view.read_object(ref)['target_ref'] == source_ref
        for _, ref in view.references('revision_requests'))


def operator_preview(view, target, instructions, *, review_execution, execution_id=None):
    """Explicit diagnosis is not a fabricated model rejection or execution failure."""
    from .research_revision import pending_requests, node_request, preview, SCHEMA as EXPLICIT
    from .preparation_resources import active_designs
    from .execution_state import read_skill_execution
    from .turn_state import pending_turn
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'paused' or pending_turn(view) is not None:
        raise StateStoreError('Operator preparation revision requires a durable idle pause.')
    _safe_model_boundary(view)
    pending = pending_requests(view)
    if len(pending) != 1 or pending[0]['schema_version'] != EXPLICIT:
        raise StateStoreError('Operator preparation revision requires one unresolved explicit parent.')
    rows = [(ref, node, design) for ref, node, design in active_designs(view) if ref.sha256 == target]
    if len(rows) != 1 or not rows[0][2].get('preparation_requirements'):
        raise StateStoreError('Operator preparation revision requires an active declared preparation target.')
    ref, node, _ = rows[0]
    if node_request(view, node['node_id']) != pending[0]:
        raise StateStoreError('Preparation target does not belong to the unresolved parent.')
    if operator_blocked(view, ref.as_dict()):
        raise StateStoreError('This preparation target already has an operator diagnosis; retain its existing recovery chain.')
    review_ref = view.reference('executions', review_execution)
    if review_ref is None:
        raise StateStoreError('Operator diagnosis requires its actual completed preparation Review.')
    review = read_skill_execution(view, review_ref)
    call, result = review['skill_invocation'], review['skill_result']
    if call['capability_id'] != 'preparation.review' or result['status'] != 'completed':
        raise StateStoreError('Operator diagnosis requires its actual completed preparation Review.')
    spec = view.get('research_artifacts', result['outputs']['spec_sha256'])
    if spec is None or spec['source_ref'] != ref.as_dict():
        raise StateStoreError('Preparation Review belongs to another scientific target.')
    consumer = author_consumer(view, ref, node)
    if consumer is None:
        report = preview(view, target, instructions, execution_id=execution_id)
    else:
        if execution_id is not None:
            raise StateStoreError('Linked preparation target uses its exact native producer.')
        if not isinstance(instructions, str) or not instructions.strip():
            raise StateStoreError('Revision instructions are required.')
        report = dict(state_ref=view.state_ref.as_dict(), target_ref=ref.as_dict(),
            execution_ref=consumer['producer_execution_ref'], instructions=instructions.strip(), consumer=consumer)
    return dict(report, parent_ref=view.reference('revision_requests', pending[0]['request_id']).as_dict(),
        origin=dict(kind='operator_preparation_diagnostic', review_execution_ref=review_ref.as_dict()))


def operator_request(view, target, instructions, *, review_execution, created_at, execution_id=None):
    from .research_revision import validate_request
    report = operator_preview(view, target, instructions, review_execution=review_execution, execution_id=execution_id)
    body = dict(schema_version=OPERATOR_SCHEMA, source_state_ref=view.state_ref.as_dict(),
        **{k:report[k] for k in ('target_ref', 'execution_ref', 'instructions', 'parent_ref', 'origin')},
        created_at=created_at)
    if 'consumer' in report:body['consumer'] = report['consumer']
    return validate_request(dict(body, request_id='revision-' + digest(body)))


def operator_apply(store, *, expected, target, instructions, review_execution, created_at, execution_id=None):
    if store.head() != expected:
        raise StateStoreError('Revision StateRef changed; preview the current state again.')
    request = operator_request(store.view(), target, instructions, review_execution=review_execution,
        created_at=created_at, execution_id=execution_id)
    ref = store.put_object('revision_request', request)
    store.commit(expected, CommitBatch((StateUpdate('revision_requests', request['request_id'], ref),),
        audit_refs=(ref,), reason='operator_preparation_revision_requested'))
    return dict(request=request, state_ref=store.head().as_dict())


def validate_operator_transition(view, batch, update):
    from .execution_state import read_skill_execution
    if len(batch.updates) != 1 or batch.terminal or view.reference('revision_requests', update.key) is not None:
        raise StateStoreError('Operator preparation diagnosis only appends one new revision request.')
    value = view.read_object(update.value)
    review = read_skill_execution(view, ObjectRef.parse(value['origin']['review_execution_ref']))
    producer = read_skill_execution(view, ObjectRef.parse(value['execution_ref']))
    expected = operator_request(view, value['target_ref']['sha256'], value['instructions'],
        review_execution=review['skill_invocation']['invocation_id'], created_at=value['created_at'],
        execution_id=None if 'consumer' in value else producer['skill_invocation']['invocation_id'])
    if value != expected or update.key != value['request_id']:
        raise StateStoreError('Operator preparation diagnosis differs from its source-bound preview.')


def _safe_model_boundary(view):
    from .model_recovery import active_calls
    from .preparation_holds import held_invocations
    held = held_invocations(view)
    for _, call in active_calls(view):
        if call['phase'] == 'committed':continue
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if call['phase'] == 'dispatched' or not any(request['operation_id'].startswith(key + ':') for key in held):
            raise StateStoreError('Unresolved unrelated model work blocks contract completion.')
