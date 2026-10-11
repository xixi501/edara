"""Policy-authored purpose of a result follow-up, bound to its actual consumer."""
from edara.errors import ArtifactValidationError
from .store_v2 import StateStoreError

SCHEMA = 'edara.result-action-intent/v1'
INSTRUCTION = ('When the selected action declares result_action_intent_schema, also return result_action_intent '
    'with schema_version edara.result-action-intent/v1, objective, rationale, completion_conditions. '
    'State the specific uncertainty and reviewed result that motivate this action. For expansion explain '
    'what new information the next experiment will add. For revision explain what must change. '
    'completion_conditions is a nonempty list of verifiable conditions. Do not copy a generic menu label.')


def validate(value):
    fields = {'schema_version', 'objective', 'rationale', 'completion_conditions'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA:
        raise ArtifactValidationError('Result action intent fields differ.')
    for key in ('objective', 'rationale'):
        if not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > 8192:
            raise ArtifactValidationError('Result action intent requires a concrete ' + key + '.')
    conditions = value['completion_conditions']
    if (not isinstance(conditions, list) or not conditions or len(conditions) > 32
            or any(not isinstance(x, str) or not x.strip() or len(x) > 2048 for x in conditions)):
        raise ArtifactValidationError('Result action intent requires bounded completion conditions.')
    return dict(value)


def resolved_action(selected, decision):
    if not selected.get('result_action_intent_schema'):
        return selected
    value = validate((decision or {}).get('result_action_intent'))
    return dict(selected, next_objective=None if selected.get('cycle_action') == 'stop' else value['objective'], cycle_reason=value['rationale'],
                cycle_completion_conditions=value['completion_conditions'])


def experiment_followup(view, inputs):
    from .experiment_commitment import commitment_for_inputs
    from .plan_state import read_plan
    from .research_cycle import review_followup_intent
    from .execution_state import read_skill_executions
    grant = commitment_for_inputs(view, inputs)
    if grant is None:
        return None
    turn = view.get('turn_decisions', grant['turn_id'])
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    node = nodes[turn['selected_action']['plan_node_id']]
    reviews = [e for e in read_skill_executions(view)
        if e['skill_invocation']['plan_node_id'] in node['dependencies']
        and e['skill_invocation']['capability_id'] == 'analysis.result.review'
        and e['skill_result']['status'] == 'completed']
    if not reviews:
        return None
    if len(reviews) != 1:
        raise StateStoreError('Follow-up experiment has ambiguous result ancestry.')
    sha = reviews[0]['skill_result']['outputs']['result_review_sha256']
    review = view.read_object(view.reference('research_artifacts', sha))
    card = view.read_object(view.reference('research_artifacts', review['execution_card_sha256']))
    previous = view.read_object(view.reference('research_artifacts', card['experiment_plan_sha256']))
    intent = review_followup_intent(view, sha, before_sequence=grant['source_state_ref']['sequence'])
    if intent is None or intent['action'] != 'expand_experiment':
        raise StateStoreError('Follow-up experiment lacks its committed expansion purpose.')
    return dict(intent=intent, result_review=review, previous_experiment=previous)


def revision_feedback(view, invocation):
    from .experiment_commitment import enabled
    if not enabled(view) or invocation.get('capability_id')!='proposal.design.revise':
        return None
    from .execution_state import read_skill_executions
    from .proposal_review_state import design_review_feedback
    from .research_workspace_v2 import ResearchArtifactReadView
    inputs=invocation['inputs']
    reviews=[e for e in read_skill_executions(view)
             if e['skill_invocation']['capability_id']=='proposal.design.review'
             and e['skill_result']['status']=='completed'
             and e['skill_result']['outputs']['ledger_sha256']==inputs['ledger_sha256']
             and e['skill_invocation']['source_state_ref']['sequence']<=invocation['source_state_ref']['sequence']]
    if not reviews:
        raise StateStoreError('Linked revision lacks its bound independent review.')
    source=reviews[-1]['skill_invocation']['inputs']
    if any(source[key]!=inputs[key] for key in
           ('candidate_sha256','method_sha256','experiment_plan_sha256','evidence_view_sha256')):
        raise StateStoreError('Revision intent belongs to another reviewed design.')
    return design_review_feedback(ResearchArtifactReadView(view),source,cycle_view=view,
        intent_before_sequence=reviews[-1]['skill_invocation']['source_state_ref']['sequence'])


def revised_design_feedback(view, inputs, *, before_sequence=None):
    """Trace immutable revision outputs to the review of their original inputs."""
    from .execution_state import read_skill_executions
    matches = [e for e in read_skill_executions(view)
        if e['skill_invocation']['capability_id']=='proposal.design.revise'
        and e['skill_result']['status']=='completed'
        and e['skill_result']['outputs']['revised_experiment_sha256']==inputs['experiment_plan_sha256']
        and (before_sequence is None or e['skill_invocation']['source_state_ref']['sequence']<before_sequence)]
    if not matches:
        return None
    execution=max(matches,key=lambda e:e['skill_invocation']['source_state_ref']['sequence'])
    outputs=execution['skill_result']['outputs']
    for source,target in (('revised_candidate_sha256','candidate_sha256'),('revised_method_sha256','method_sha256')):
        if outputs[source]!=inputs[target]:
            raise StateStoreError('Revised feedback differs from its bound design outputs.')
    if execution['skill_invocation']['inputs']['evidence_view_sha256']!=inputs['evidence_view_sha256']:
        raise StateStoreError('Revised feedback differs from its evidence binding.')
    feedback=revision_feedback(view,execution['skill_invocation'])
    # Each recursive step follows an earlier committed review. Keep the
    # original scientific feedback stable across successive repairs.
    if feedback is not None and set(feedback)=={'revised_from_feedback'}:
        return feedback['revised_from_feedback']
    return feedback
