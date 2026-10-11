"""Discovery choices derived from native executions and frozen task authority."""
import json
from . import resource_discovery as contract
from .preparation import artifact_sha256
from .store_v2 import StateRef,ObjectRef,StateStoreError,digest

COLLECTION='resource_selections'


def history(view):
    from .execution_state import read_skill_executions
    return [e for e in read_skill_executions(view)
            if e['skill_invocation']['capability_id'] in contract.CAPABILITIES
            and e['skill_result']['status']=='completed']


def next_request(view):
    config=contract.effective(view)
    if config is None:return None
    rows=history(view);phase='plan';round_number=1
    if rows:
        last=view.read_object(view.reference('research_artifacts',rows[-1]['skill_result']['outputs']['record_sha256']))
        request=view.read_object(view.reference('research_artifacts',last['request_sha256']))
        round_number=request['round']
        if last['passed']:
            if last['phase']=='prepare':return None
            phase=contract.PHASES[contract.PHASES.index(last['phase'])+1]
        else:
            from .stage_checkpoints import effective_skill_specs
            from .resource_skills import inspection_candidates
            version=next(s['skill_version'] for s in effective_skill_specs(view) if s['capability_id']=='resource.inspect')
            batch_request=dict(history=[r['skill_result']['outputs']['record_sha256'] for r in rows])
            def read(sha):return view.read_object(view.reference('research_artifacts',sha))
            continuing_batch=last['phase']=='inspect' or last['phase']=='select' and last['payload'].get('decision')=='inspect_more'
            if continuing_batch and version in {'v2','v3','v4'} and inspection_candidates(batch_request,read,config,version=version):
                phase='inspect'
            else:
                if last['payload'].get('decision')=='stop' or round_number>=config['max_rounds']:return None
                round_number+=1
    root=view.get('task','root')
    return contract.validate_request(dict(schema_version=contract.REQUEST,phase=phase,round=round_number,
        task_ref=view.reference('task','root').as_dict(),config_ref=root['config_capsule'],
        history=[r['skill_result']['outputs']['record_sha256'] for r in rows]))


def initial_node(view):
    request=next_request(view)
    return dict(node_id='node-resource-initial',capability_id='resource.plan',dependencies=[],state='ready',
                compatibility_stage_hint=None,legacy_step_id=None),request


def available(context):
    view=context.store.view
    request=next_request(view)
    if request is None:return []
    # A pending selection is executed before another version can be selected.
    if any(n['capability_id'] in contract.CAPABILITIES and n['state'] in {'pending','ready'} for n in context.plan['nodes']):return []
    rows=history(view)
    deps=([rows[-1]['skill_invocation']['plan_node_id']] if rows and rows[-1]['skill_result']['outputs']['passed'] else [])
    key=digest(request)
    if any(n['node_id']=='node-resource-'+key for n in context.plan['nodes']):return []
    return [dict(key=key,node_id='node-resource-'+key,request=request,dependencies=deps)]


def candidates(context):
    result=[]
    for row in available(context):
        capability='resource.'+row['request']['phase']
        from .stage_checkpoints import effective_skill_specs
        inspection_version=next(s['skill_version'] for s in effective_skill_specs(context.store.view) if s['capability_id']=='resource.inspect')
        recovery=(' Each inspection uses the next unattempted candidate batch and permits one separately journaled retry for an empty transient connection failure; previous failures remain.'
                  if capability=='resource.inspect' and inspection_version in {'v3','v4'} else '')
        if capability=='resource.inspect' and inspection_version=='v4':
            from .resource_skills import inspection_frontier
            view=context.store.view
            pending=inspection_frontier(row['request'],lambda sha:view.read_object(view.reference('research_artifacts',sha)),version='v4')
            limit=contract.effective(view)['max_inspections']
            recovery+=' Saved uninspected frontier: '+json.dumps(dict(remaining_count=len(pending),
                next_batch=[r['candidate_id'] for r in pending[:limit]],
                candidates=[r['candidate_id'] for r in pending]),sort_keys=True)+'.'
        node=dict(node_id=row['node_id'],capability_id=capability,dependencies=row['dependencies'],state='pending')
        result.append(dict(action_type='propose_plan_delta',capability_id=capability,plan_node_id=node['node_id'],
            description='Discover authorized public resources: '+capability+' (version '+str(row['request']['round'])+').'+recovery
                +'\n<node>\n'+json.dumps(node,sort_keys=True)+'\n</node>\n<materials>\n'
                +json.dumps(['resource:'+row['key']])+'\n</materials>'))
    return result


def selection(view,turn):
    from .native_routing import native_routing_context
    from .parameterized_planning import turn_materials
    source=view.at(StateRef.parse(turn['source_state_ref']))
    rows=[r for r in available(native_routing_context(source)) if turn_materials(view,turn)==['resource:'+r['key']]]
    if len(rows)!=1 or rows[0]['node_id']!=turn['policy_decision']['add_nodes'][0]['node_id']:
        raise StateStoreError('Resource selection differs from its frozen Policy option.')
    row=rows[0]
    return contract.validate_selection(dict(schema_version=contract.SELECTION,source_state_ref=source.state_ref.as_dict(),
        turn_ref=view.reference('turn_decisions',turn['turn_id']).as_dict(),request=row['request'],
        dependencies=row['dependencies'],research_intent=turn['policy_decision']['research_intent']))


def inputs(view,node):
    if node['node_id']=='node-resource-initial':
        request=view.get('resource_requests_native','initial')
        if history(view):raise StateStoreError('Initial discovery cannot replace completed work.')
    else:
        row=view.get(COLLECTION,node['node_id'])
        if row is None or node['dependencies']!=row['dependencies']:raise StateStoreError('Resource invocation lacks its selection.')
        request=row['request']
    if request is None or node['capability_id']!='resource.'+request['phase']:
        raise StateStoreError('Resource invocation changed its selected phase.')
    return dict(request_sha256=artifact_sha256(request))


def prepare_turn(kernel,plan,*,standalone=False):
    context=kernel.context
    if context is None or contract.effective(context.store.view) is None:return None
    from .kernel_types import PreparedAgentTurn
    from .research_autonomy import derive_research_obligation_state,obligation_state_sha256
    obligations=derive_research_obligation_state(plan)
    ready=[n for n in plan['nodes'] if n['state']=='ready' and n['capability_id'] in contract.CAPABILITIES]
    if ready:
        node=ready[0]
        return PreparedAgentTurn(plan_node=node,legal_actions=(),auto_action=dict(action_type='execute_skill',
            capability_id=node['capability_id'],plan_node_id=node['node_id'],description='Execute the selected resource discovery stage.'),
            auto_rule_id='policy-selected-resource/v1',obligation_state=obligations,obligation_state_sha256=obligation_state_sha256(obligations))
    drafts=candidates(context)
    from .output_feedback import repair_choices
    drafts += [choice for choice in repair_choices(context)
               if choice['capability_id'] in contract.CAPABILITIES
               or standalone and choice['capability_id'].startswith('preparation.')]
    if not drafts and not standalone:return None
    from .parameterized_planning import catalogue
    actions,materials=catalogue(drafts)
    focus=plan['nodes'][0]
    if not drafts:
        try:completion(context.store.view)
        except StateStoreError:pass
        else:actions.append(dict(action_type='propose_finish',capability_id='agent.completion.review',
            plan_node_id=focus['node_id'],description='Complete the independently verified resource preparation engineering task.'))
    actions.append(dict(action_type='pause',capability_id='agent.control.pause',plan_node_id=focus['node_id'],
        description='Stop with the saved resource failures, alternatives and remaining obligations.'))
    return PreparedAgentTurn(plan_node=focus,legal_actions=tuple(dict(action_id=kernel._legal_id(a),**a) for a in actions),
        materials=materials,obligation_state=obligations,obligation_state_sha256=obligation_state_sha256(obligations))


def requirement_sources(view):
    from .plan_state import read_plan
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    found=[]
    for execution in history(view):
        node=nodes[execution['skill_invocation']['plan_node_id']]
        if node['state']!='verified' or node['capability_id']!='resource.prepare':continue
        record=view.read_object(view.reference('research_artifacts',execution['skill_result']['outputs']['record_sha256']))
        ref=view.reference('research_artifacts',record['payload']['requirement_sha256'])
        found.append((ref,node,view.read_object(ref)))
    return found


def completion(view):
    from .preparation_resources import missing
    from .execution_state import read_skill_executions
    sources=requirement_sources(view)
    if not sources:raise StateStoreError('Resource preparation has no committed author requirement.')
    source,_,requirement=sources[-1]
    if missing(view,requirement['preparation_requirements'][0]):raise StateStoreError('Resource preparation authority changed.')
    for row in reversed(read_skill_executions(view)):
        if row['skill_invocation']['capability_id']!='preparation.verify' or row['skill_result']['status']!='completed':continue
        receipt_ref=view.reference('research_artifacts',row['skill_result']['outputs']['record_sha256'])
        receipt=view.read_object(receipt_ref)
        spec=view.read_object(view.reference('research_artifacts',receipt['spec_sha256']))
        if spec['source_ref']==source.as_dict() and receipt['passed']:
            from .preparation_planning import verified_receipt
            if verified_receipt(view,source,requirement['preparation_requirements'][0]) is None:
                raise StateStoreError('Verified preparation resource bindings are no longer current.')
            return contract.validate_completion(dict(schema_version=contract.COMPLETION,source_state_ref=view.state_ref.as_dict(),
                requirement_ref=source.as_dict(),receipt_ref=receipt_ref.as_dict(),verdict='resource_preparation_verified'))
    raise StateStoreError('Resource preparation lacks independent verification.')


def model_input(view,*,role,invocation_id):
    if role=='policy' or not invocation_id:return None
    prepared=view.get('skill_invocations',invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] not in {'resource.'+p for p in contract.MODEL_PHASES}:return None
    if role!='proposer':raise StateStoreError('Discovery author role changed.')
    call=prepared['invocation'];ref=view.reference('research_artifacts',call['inputs']['request_sha256'])
    from .resource_skills import messages
    def read(sha):return view.read_object(view.reference('research_artifacts',sha))
    request=view.read_object(ref)
    body=messages(request,read,view,version=prepared['skill_spec']['skill_version'])
    from .output_feedback import repair_feedback,corrected_output_prompt,previous_output
    feedback=repair_feedback(view,call)
    if feedback is not None:
        failed=view.get('model_calls',feedback['call_ids'][-1])
        saved=view.read_object(ObjectRef.parse(failed['request_ref']))
        from .output_context import scientific_suffix
        if scientific_suffix(saved['operation_id'])==f'{role}:0':
            body['prompt']=corrected_output_prompt(body['prompt'],feedback,
                view.get('repair_requests',call['plan_node_id']),role,previous=previous_output(view,feedback))
    return (ref,),body


class Coordinator:
    capability_ids=frozenset(contract.CAPABILITIES)
    def reduce_execution(self,context,execution):
        from .capability_routing import CapabilityReduction
        return CapabilityReduction()
