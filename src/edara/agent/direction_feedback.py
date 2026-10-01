"""Scoped direction feedback from immutable decisions and independent result reviews."""
from __future__ import annotations

from edara.errors import ArtifactValidationError
from .store_v2 import StateStoreError

SCHEMA = 'edara.direction-assessment/v1'
INSTRUCTION = (
    'For a legal task_control action with direction_assessment_schema, add direction_assessment '
    'with exactly schema_version=edara.direction-assessment/v1, decision_basis, rationale and reopen_conditions. '
    'decision_basis is reviewed_result, insufficient_evidence, low_expected_value or engineering_or_budget. '
    'Use reviewed_result only when the action binds an independently scientifically valid result. '
    'rationale is specific nonempty text; reopen_conditions is a nonempty list of concrete conditions. '
    'An engineering failure is never a negative scientific finding. Low expected value is a resource '
    'decision, not a falsified hypothesis. Previous feedback applies only to its bound hypothesis, '
    'execution conditions and measurements; explain a new direction in light of that evidence.')


def validate_assessment(value, *, has_review):
    from .policy import _safe_text, _safe_texts
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'decision_basis', 'rationale', 'reopen_conditions'}
            or value['schema_version'] != SCHEMA
            or value['decision_basis'] not in {'reviewed_result', 'insufficient_evidence', 'low_expected_value', 'engineering_or_budget'}):
        raise ArtifactValidationError('Direction assessment fields differ.')
    if value['decision_basis'] == 'reviewed_result' and not has_review:
        raise ArtifactValidationError('A scientific direction assessment requires its independent result review.')
    checked = dict(value, rationale=_safe_text(value['rationale'], 'Direction rationale', limit=8192),
        reopen_conditions=_safe_texts(value['reopen_conditions'], 'Direction reopening conditions'))
    if not checked['reopen_conditions']:
        raise ArtifactValidationError('Direction assessment requires explicit reopening conditions.')
    return checked


def record_for_turn(view, turn):
    value = (turn.get('policy_decision') or {}).get('direction_assessment')
    if value is None:
        return None
    action = turn['selected_action']
    review_sha = action.get('cycle_parent_result_review_sha256')
    assessment = validate_assessment(value, has_review=review_sha is not None)
    evidence = None
    if review_sha is not None:
        from .api_analysis import validate_review
        from .proposal_contracts import validate_complete_execution_card
        ref = view.reference('research_artifacts', review_sha)
        if ref is None:
            raise StateStoreError('Direction feedback lacks its committed scientific review.')
        review = validate_review(view.read_object(ref))
        if not review['scientifically_valid']:
            raise StateStoreError('Invalid analysis cannot support scientific direction feedback.')
        card_ref = view.reference('research_artifacts', review['execution_card_sha256'])
        if card_ref is None:
            raise StateStoreError('Direction feedback lacks its reviewed execution conditions.')
        card = validate_complete_execution_card(view.read_object(card_ref))
        evidence = dict(review_sha256=review_sha, outcome=review['outcome'],
            conclusions=review['conclusions'], limitations=review['limitations'],
            execution_card_sha256=review['execution_card_sha256'],
            hypothesis_sha256=card['candidate_sha256'], method_sha256=card['method_sha256'],
            experiment_plan_sha256=card['experiment_plan_sha256'],
            conditions=card.get('subject_api', {}).get('conditions'), measurements=card['measurements'])
    return dict(schema_version='edara.direction-feedback/v1', turn_id=turn['turn_id'],
        source_state_ref=turn['source_state_ref'], action=action['control_kind'],
        assessment=assessment, scientific_evidence=evidence)


def history(view):
    from .experiment_commitment import enabled
    if not enabled(view):
        return []
    rows = []
    for key, ref in view.references('turn_decisions'):
        if view.reference('turn_outcomes', key) is not None:
            record = record_for_turn(view, view.read_object(ref))
            if record is not None:
                rows.append(record)
    return sorted(rows, key=lambda row: (row['source_state_ref']['sequence'], row['turn_id']))



def planning_materials(view, turn):
    if turn['policy_decision']['schema_version'] == 'edara.agent-policy-decision/v3':
        from .parameterized_planning import turn_materials
        return [m.removeprefix('direction:') for m in turn_materials(view, turn) if m.startswith('direction:')]
    return []


def prepare_direction_turn(context, plan):
    if context is None:
        return None
    from .experiment_commitment import enabled
    view = context.store.view
    if not enabled(view):
        return None
    from .task_control import research_request_for_node
    pending = [(node, research_request_for_node(view, node['node_id'])) for node in plan['nodes']
               if node['capability_id'] == 'agent.plan.extend' and node['state'] == 'ready']
    pending = [(node, req) for node, req in pending if req is not None]
    if not pending:
        return None
    if len(pending) != 1:
        raise StateStoreError('Direction planning requires one bound successor request.')
    planning, request = pending[0]
    from .research_capability_routing import research_node
    from .contracts import canonical_json_bytes
    from .parameterized_planning import catalogue
    from .kernel_types import PreparedAgentTurn
    from .research_autonomy import derive_research_obligation_state, obligation_state_sha256
    import json
    node = research_node('research.topic.frame', [], {'direction_request': request['request_id']}, state='pending')
    selected = {k:node[k] for k in ('node_id', 'capability_id', 'dependencies', 'state')}
    draft = dict(action_type='propose_plan_delta', capability_id='research.topic.frame',
        plan_node_id=node['node_id'], description='Frame a successor direction from the preserved objective and feedback. '
        'State its bounded question in research_intent; use prior negative findings only within their tested scope.'
        + '\n<node>\n' + canonical_json_bytes(selected).decode().strip() + '\n</node>\n<materials>\n'
        + json.dumps(['direction:' + request['request_id']]) + '\n</materials>')
    actions, materials = catalogue([draft])
    from .research_kernel import ResearchEvidenceAgentKernel
    actions = [dict(action_id=ResearchEvidenceAgentKernel._legal_id(a), **a) for a in actions]
    actions.append(dict(action_id='agent.control.pause', action_type='pause', capability_id='agent.control.pause',
        plan_node_id=planning['node_id'], description='Pause while the next research question remains unresolved.'))
    obligations = derive_research_obligation_state(plan)
    return PreparedAgentTurn(plan_node=planning, legal_actions=tuple(actions), materials=materials,
        obligation_state=obligations, obligation_state_sha256=obligation_state_sha256(obligations))
