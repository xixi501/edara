"""Policy-authored experiment feedback, bound to the saved selection turn."""
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .store_v2 import ObjectRef, StateRef, StateStoreError

ACTION_SCHEMA = 'edara.agent-research-action/v1'
DECISION_SCHEMA = 'edara.agent-policy-decision/v4'
FEEDBACK_SCHEMA = 'edara.experiment-feedback-decision/v3'


def require_executed_followup(decision, decision_node_id, nodes, executions):
    """A selected action or an open request is not an executed research follow-up."""
    if decision['schema_version']!=FEEDBACK_SCHEMA or decision['action']=='stop':
        return
    if decision['action']=='supplement_evidence':
        # The request artifact itself is not completion.  A descendant query
        # plan (and its normal evidence route) is the auditable hand-off.
        descendants = {decision_node_id}
        while True:
            expanded = descendants | {key for key,node in nodes.items()
                                       if any(d in descendants for d in node['dependencies'])}
            if expanded == descendants:
                break
            descendants = expanded
        from .research_evidence_skills import QUERY_PLAN_CAPABILITY
        if any(execution['skill_invocation']['plan_node_id'] in descendants
               and execution['skill_invocation']['capability_id'] == QUERY_PLAN_CAPABILITY
               and execution['skill_result']['status'] == 'completed'
               for execution in executions):
            return
        raise StateStoreError('Evidence follow-up remains open: it has not produced a committed query plan.')
    from .experiment_skills import EXPERIMENT_RUN_CAPABILITY
    from .proposal_skills import PACKAGE_PROJECT_CAPABILITY
    required = PACKAGE_PROJECT_CAPABILITY if decision['action']=='revise_proposal' else EXPERIMENT_RUN_CAPABILITY
    descendants = {decision_node_id}
    while True:
        expanded = descendants | {key for key,node in nodes.items() if any(d in descendants for d in node['dependencies'])}
        if expanded==descendants:
            break
        descendants = expanded
    for execution in executions:
        call,result = execution['skill_invocation'],execution['skill_result']
        if (call['plan_node_id'] in descendants and call['capability_id']==required
                and nodes[call['plan_node_id']]['state']=='verified' and result['status']=='completed'
                and (required!=EXPERIMENT_RUN_CAPABILITY or result['outputs'].get('succeeded') is True)):
            return
    raise StateStoreError('Selected feedback has not produced its required reviewed design or valid experiment.')


def validate_action(value, *, view):
    from .policy import validate_policy_decision_v2, POLICY_DECISION_V2_SCHEMA
    if value.get('schema_version')==ACTION_SCHEMA:
        if set(value) != {'schema_version','selection','action_parameters'}:
            raise ArtifactValidationError('Research action must bind a selection and explicit feedback parameters.')
        base = validate_policy_decision_v2(value['selection'],view=view)
        parameters = value['action_parameters']
    else:
        parameters = value.get('action_parameters')
        base = validate_policy_decision_v2({k:v for k,v in value.items() if k!='action_parameters'} | {'schema_version':POLICY_DECISION_V2_SCHEMA},view=view)
    selected = next(a for a in view['legal_actions'] if a['action_id']==base['selected_action_id'])
    if base['decision_type']!='execute_action' or not selected['capability_id'].startswith('experiment.feedback.'):
        raise ArtifactValidationError('Explicit experiment feedback requires its bound feedback Skill.')
    if not isinstance(parameters,dict) or set(parameters) != {'reason','target_problem','next_objective','parameters','finding_indices'}:
        raise ArtifactValidationError('Feedback must state its reason, problem, next objective and concrete parameters.')
    for key in ('reason','target_problem'):
        if not isinstance(parameters[key],str) or not parameters[key].strip():
            raise ArtifactValidationError('Feedback reasoning is empty.')
    stop = selected['capability_id']=='experiment.feedback.stop'
    if (stop and parameters['next_objective'] is not None) or (not stop and (not isinstance(parameters['next_objective'],str) or not parameters['next_objective'].strip())):
        raise ArtifactValidationError('Feedback objective must match the selected stop or continuation.')
    indices = parameters['finding_indices']
    if not isinstance(indices,list) or not indices or any(type(i) is not int or i<0 for i in indices) or len(set(indices))!=len(indices):
        raise ArtifactValidationError('Select explicit indices from the bound result review findings.')
    values = parameters['parameters']
    if not isinstance(values,dict) or not values or any(not isinstance(k,str) or not k or not isinstance(v,str) or not v for k,v in values.items()):
        raise ArtifactValidationError('Feedback parameters must be a nonempty string map.')
    return dict(base,schema_version=DECISION_SCHEMA,action_parameters=parameters)


def feedback_materials(view, policy_view):
    from .native_routing import native_routing_context
    from .proposal_capability_routing import ProposalDesignCoordinator
    result = []
    context = native_routing_context(view)
    coordinator = ProposalDesignCoordinator(context)
    nodes = {n['node_id']:n for n in context.plan['nodes']}
    for action in policy_view['legal_actions']:
        if not action['capability_id'].startswith('experiment.feedback.'):
            continue
        inputs = coordinator.prepare_invocation(context,nodes[action['plan_node_id']])
        review = context.workspace.read_json(inputs['result_review_sha256'])
        result.append(dict(action_id=action['action_id'],result_review_sha256=inputs['result_review_sha256'],
                           verdict=review['verdict'],findings=review['findings'],limitations=review['limitations']))
    return result


def validate_native_selection(state, payload, *, view):
    from .policy import validate_policy_decision_v2
    from .exploration_design import joint_exploration
    result = validate_policy_decision_v2(payload,view=view)
    selected = next(a for a in view['legal_actions'] if a['action_id']==result['selected_action_id'])
    if joint_exploration(state) and selected['capability_id'].startswith('experiment.feedback.'):
        if result['schema_version'] != DECISION_SCHEMA:
            raise ArtifactValidationError('Choose a concrete feedback problem and parameters using edara.agent-research-action/v1.')
        material = next(m for m in feedback_materials(state,view) if m['action_id']==result['selected_action_id'])
        if any(i>=len(material['findings']) for i in result['action_parameters']['finding_indices']):
            raise ArtifactValidationError('Feedback selected a finding outside its actual result review.')
    return result


def build_feedback(view, call, review):
    from .turn_state import pending_turn
    from .experiment_skills import FEEDBACK_ACTIONS
    from .experiment_cycle import _content_id, validate_feedback_decision
    turn = pending_turn(view)
    if turn is None or turn['mode']!='policy' or any(turn['selected_action'][k]!=call[k] for k in ('capability_id','plan_node_id')):
        raise StateStoreError('Feedback execution lacks its committed Policy choice.')
    decision = turn['policy_decision']
    if decision['schema_version'] != DECISION_SCHEMA:
        raise StateStoreError('Feedback cannot invent parameters absent from the Policy response.')
    p = decision['action_parameters']
    if any(i>=len(review['findings']) for i in p['finding_indices']):
        raise StateStoreError('Selected feedback findings differ from the bound result review.')
    body = dict(schema_version=FEEDBACK_SCHEMA,source_state_ref=call['source_state_ref'],
        result_review_sha256=call['inputs']['result_review_sha256'],action=FEEDBACK_ACTIONS[call['capability_id']],
        reason=p['reason'],target_problem=p['target_problem'],next_objective=p['next_objective'],parameters=p['parameters'],
        review_verdict=review['verdict'],created_at=call['created_at'],
        policy_turn_ref=view.reference('turn_decisions',turn['turn_id']).as_dict(),
        selected_findings=[review['findings'][i] for i in p['finding_indices']])
    return validate_feedback_decision(dict(body,decision_id=_content_id('experiment-feedback',body)))
