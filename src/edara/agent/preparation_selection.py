"""Source-bound native preparation selection, without a separate scheduler."""
from .preparation import artifact_sha256
import json
from .store_v2 import StateRef,ObjectRef,StateStoreError,digest
from .preparation import build_spec,validate_spec
from .preparation_authority import current,CAPABILITIES

SCHEMA='edara.preparation-selection/v1'
COLLECTION='preparation_selections'
ORDER=('acquire','environment','generate','review','run','verify')


def validate(value):
    from .resources import exact
    exact(value, {'schema_version','source_state_ref','turn_ref','spec','capability_id','previous_sha256',
                  'dependencies','research_intent'}, 'PreparationSelection')
    if value['schema_version']!=SCHEMA or value['capability_id'] not in CAPABILITIES:
        raise StateStoreError('Unknown preparation selection.')
    StateRef.parse(value['source_state_ref']);ObjectRef.parse(value['turn_ref']);validate_spec(value['spec'])
    from .preparation import sha
    sha(value['previous_sha256'],'selection.previous')
    return value


def binding_key(spec,capability,previous):
    return digest(dict(spec=spec,capability=capability,previous=previous))


def available(context):
    view=context.store.view
    if current(view) is None: return []
    from .research_capability_routing import outputs_by_node
    from .execution_state import read_skill_executions
    outputs=outputs_by_node(context.store);nodes={n['node_id']:n for n in context.plan['nodes']}
    executions=read_skill_executions(view);result=[]
    from .preparation_resources import requirements, resource_request_id
    for source_ref,node_id,requirement in requirements(view):
        from .preparation_revision import operator_blocked
        if operator_blocked(view, source_ref.as_dict()):continue
        node=nodes[node_id]
        from .preparation_resources import missing
        if missing(view, requirement):
            continue
        from .resources import get as resource_record
        request_id = resource_request_id(requirement)
        question = resource_record(view, 'resource_requests', request_id)
        if question is not None and question['status'] in {'declined', 'deferred', 'withdrawn', 'superseded'}:
            continue
        ids=set(requirement['resources'])|{x['resource_id'] for x in requirement['inputs']}|{requirement['environment']['resource_id']}
        ids|={x['resource_id'] for x in requirement['environment']['wheels']}
        refs={c+'/'+rid:ref.as_dict() for rid in sorted(ids) for c in ('resources','resource_grants','resource_verifications')
              if (ref:=view.reference(c,rid)) is not None}
        from . import preparation_workspace as workspace
        spec=build_spec(source_ref,requirement,refs,created_at=current(view)['created_at'],workspace=workspace.effective(view))
        from .preparation_resources import source_dependencies
        previous='0'*64;dependencies=source_dependencies(node)
        if workspace.enabled(spec):
            from .scientific_feasibility import preparation_source_issues
            from .scientific_authority import enabled as science_enabled
            if science_enabled(view) and preparation_source_issues(view,source_ref):continue
            row=workspace.available_chain(context,spec,dependencies)
            if row is not None:result.append(row)
            continue
        for phase in ORDER:
            cap='preparation.'+phase;key=binding_key(spec,cap,previous);node_id='node-preparation-'+key
            prior=view.get(COLLECTION,node_id)
            if prior is None:
                from .scientific_feasibility import preparation_source_issues
                from .scientific_authority import enabled as science_enabled
                source=view.read_object(source_ref)
                if (science_enabled(view) and phase in {'generate','review','run','verify'}
                        and preparation_source_issues(view,source_ref)):break
                result.append(dict(spec=spec,capability_id=cap,previous_sha256=previous,
                    dependencies=sorted(dependencies),key=key,node_id=node_id))
                break
            matches=[e for e in executions if e['skill_invocation']['capability_id']==cap
                     and e['skill_invocation']['inputs']==dict(spec_sha256=artifact_sha256(spec),previous_sha256=previous)]
            if not matches: break
            done=matches[-1]['skill_result']
            if done['status']!='completed' or done['outputs'].get('passed') is not True: break
            previous=done['outputs']['record_sha256'];dependencies=[matches[-1]['skill_invocation']['plan_node_id']]
    return result


def candidates(context):
    result=[]
    for row in available(context):
        recovery=''
        if row['capability_id']=='preparation.environment' and row['key']!=binding_key(row['spec'],row['capability_id'],row['previous_sha256']):
            recovery=' One v3 recovery of the saved v2 installation timeout uses same-mount staging; image, wheels and resource limits remain frozen, and the failed operation is retained.'
        node=dict(node_id=row['node_id'],capability_id=row['capability_id'],dependencies=row['dependencies'],state='pending')
        result.append(dict(action_type='propose_plan_delta',capability_id=row['capability_id'],plan_node_id=row['node_id'],
            description='Prepare '+row['spec']['requirement']['description']+'; '+row['capability_id']+'.'+recovery
                +'\n<node>\n'+json.dumps(node,sort_keys=True)+'\n</node>\n<materials>\n'
                +json.dumps(['preparation:'+row['key']])+'\n</materials>'))
    return result


def selection(view,turn):
    from .native_routing import native_routing_context
    from .parameterized_planning import turn_materials
    source=view.at(StateRef.parse(turn['source_state_ref']))
    material=turn_materials(view,turn)
    rows=[r for r in available(native_routing_context(source)) if material==['preparation:'+r['key']]]
    if len(rows)!=1: raise StateStoreError('Preparation selection is not a frozen Policy option.')
    row=rows[0]
    if turn['policy_decision']['add_nodes'][0]['node_id']!=row['node_id']:
        raise StateStoreError('Preparation node identity changed.')
    return validate(dict(schema_version=SCHEMA,source_state_ref=source.state_ref.as_dict(),
        turn_ref=view.reference('turn_decisions',turn['turn_id']).as_dict(),
        spec=row['spec'],capability_id=row['capability_id'],previous_sha256=row['previous_sha256'],
        dependencies=row['dependencies'],research_intent=turn['policy_decision']['research_intent']))


def inputs(view,node):
    record=view.get(COLLECTION,node['node_id'])
    if record is None: raise StateStoreError('Preparation invocation has no Policy source.')
    record=validate(record)
    if node['capability_id']!=record['capability_id'] or node['dependencies']!=record['dependencies']:
        raise StateStoreError('Preparation invocation differs from its selected material.')
    for path,ref in record['spec']['resource_refs'].items():
        c,key=path.split('/',1)
        if view.reference(c,key)!=ObjectRef.parse(ref): raise StateStoreError('Preparation resource binding changed; replan.')
    return dict(spec_sha256=artifact_sha256(record['spec']),previous_sha256=record['previous_sha256'])


def validate_transition(view,batch):
    for update in batch.updates:
        if update.collection!=COLLECTION: continue
        row=validate(view.read_object(update.value));turn=view.read_object(ObjectRef.parse(row['turn_ref']))
        if row!=selection(view,turn) or view.reference(COLLECTION,update.key) is not None:
            raise StateStoreError('Preparation selection was forged or repeated.')
        if not any(u.collection=='turn_outcomes' and u.key==turn['turn_id'] for u in batch.updates):
            raise StateStoreError('Preparation must commit atomically with its native Policy plan delta.')
        if not any(u.collection=='research_artifacts' and u.value.sha256==artifact_sha256(row['spec']) for u in batch.updates):
            raise StateStoreError('Preparation selection lacks its frozen specification.')


def prepare_turn(kernel,plan):
    context=kernel.context
    if context is None or current(context.store.view) is None: return None
    from .kernel_types import PreparedAgentTurn
    from .research_autonomy import derive_research_obligation_state,obligation_state_sha256
    obligations=derive_research_obligation_state(plan)
    from .preparation_planning import node_blockers
    ready=[n for n in plan['nodes'] if n['state']=='ready' and n['capability_id'] in CAPABILITIES and not node_blockers(context,n)]
    if ready:
        node=ready[0]
        return PreparedAgentTurn(plan_node=node,legal_actions=(),
            auto_action=dict(action_type='execute_skill',capability_id=node['capability_id'],plan_node_id=node['node_id'],description='Execute Policy-selected preparation.'),
            auto_rule_id='policy-selected-preparation/v1',obligation_state=obligations,obligation_state_sha256=obligation_state_sha256(obligations))
    drafts=candidates(context)
    if not drafts: return None
    from .parameterized_planning import catalogue
    actions,materials=catalogue(drafts)
    actions.append(dict(action_type='pause',capability_id='agent.control.pause',plan_node_id=plan['nodes'][0]['node_id'],description='Pause with unmet preparation dependencies.'))
    return PreparedAgentTurn(plan_node=plan['nodes'][0],legal_actions=tuple(dict(action_id=kernel._legal_id(a),**a) for a in actions),
        materials=materials,obligation_state=obligations,obligation_state_sha256=obligation_state_sha256(obligations))

class PreparationCoordinator:
    capability_ids=frozenset(CAPABILITIES)
    def reduce_execution(self,context,execution):
        from .capability_routing import CapabilityReduction
        return CapabilityReduction()


def model_input(view,*,role,invocation_id):
    # The shared context object may retain the previous executor binding when
    # Policy selects the next action. Policy has its own source-bound view.
    if role == 'policy' or not invocation_id: return None
    prepared=view.get('skill_invocations',invocation_id)
    if prepared is None: return None
    call=prepared['invocation'];cap=call['capability_id']
    if cap not in {'preparation.generate','preparation.review'}: return None
    if role!=('proposer' if cap.endswith('generate') else 'scientific_reviewer'):
        raise StateStoreError('Preparation model role differs from its registered producer.')
    from .preparation_skills import messages
    spec_ref=view.reference('research_artifacts',call['inputs']['spec_sha256'])
    previous_ref=view.reference('research_artifacts',call['inputs']['previous_sha256'])
    if spec_ref is None or previous_ref is None: raise StateStoreError('Preparation model has uncommitted inputs.')
    def read(sha):
        ref=view.reference('research_artifacts',sha)
        if ref is None:raise StateStoreError('Preparation source is outside its frozen view.')
        return view.read_object(ref)
    def read_bytes(sha):
        ref=view.reference('research_artifacts',sha)
        if ref is None:raise StateStoreError('Preparation logs are outside the frozen view.')
        return view.read_blob(ref)
    body=messages(cap,view.read_object(spec_ref),view.read_object(previous_ref),read=read,read_bytes=read_bytes)
    from .output_feedback import repair_feedback, corrected_output_prompt, previous_output
    feedback=repair_feedback(view,call)
    if feedback is not None:
        failed=view.get('model_calls',feedback['call_ids'][-1])
        request=view.read_object(ObjectRef.parse(failed['request_ref']))
        from .output_context import scientific_suffix
        if scientific_suffix(request['operation_id']) == f'{role}:0':
            repair=view.get('repair_requests',call['plan_node_id'])
            body['prompt']=corrected_output_prompt(body['prompt'],feedback,repair,role,
                                                    previous=previous_output(view,feedback))
    return (spec_ref,previous_ref),body
