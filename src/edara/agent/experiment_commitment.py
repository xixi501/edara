"""Policy-owned experiment allocations, bound to the captured decision and materials."""
from __future__ import annotations

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256
from .store_v2 import StateStoreError

SCHEMA = 'edara.experiment-commitment/v1'
BUDGET_STOP_CODES = frozenset({'experiment_call_limit', 'experiment_budget_exhausted', 'experiment_reserve_protected', 'experiment_plan_unaffordable'})
FIELDS = {'schema_version', 'key_uncertainty', 'scope_reason', 'collection_cost_limit_microusd',
          'collection_call_limit', 'analysis_review_reserve_microusd',
          'continue_conditions', 'upgrade_conditions', 'revise_conditions', 'shelve_conditions'}
INSTRUCTION = (
    'When the selected legal action has experiment_commitment_schema, add exactly one top-level '
    'experiment_commitment object. Its schema_version is edara.experiment-commitment/v1; '
    'key_uncertainty and scope_reason are concrete nonempty text; collection_cost_limit_microusd, '
    'collection_call_limit and analysis_review_reserve_microusd are positive integers. '
    'One USD equals 1000000 microusd. The collection limit plus analysis/review reserve cannot exceed '
    'remaining_budget.cost_microusd. Supply nonempty lists of concrete continue_conditions, '
    'upgrade_conditions, revise_conditions and shelve_conditions. Choose scientifically meaningful '
    'scale within those bounds; if none fits, choose pause or another legal action. This allocates '
    'existing funds and cannot increase campaign authorization. For other actions omit the field. '
    'A structural repair carries its original commitment; do not allocate a new one.')


def validate_commitment(value, *, remaining_microusd=None):
    from .policy import _safe_text, _safe_texts
    if not isinstance(value, dict) or set(value) != FIELDS or value['schema_version'] != SCHEMA:
        raise ArtifactValidationError('Experiment commitment fields differ.')
    checked = dict(value)
    for field in ('key_uncertainty', 'scope_reason'):
        checked[field] = _safe_text(value[field], 'Experiment commitment ' + field, limit=4096)
    for field in ('collection_cost_limit_microusd', 'collection_call_limit', 'analysis_review_reserve_microusd'):
        if type(value[field]) is not int or value[field] <= 0:
            raise ArtifactValidationError('Experiment commitment requires a positive integer: ' + field)
    for field in ('continue_conditions', 'upgrade_conditions', 'revise_conditions', 'shelve_conditions'):
        checked[field] = _safe_texts(value[field], 'Experiment commitment ' + field)
        if not checked[field]:
            raise ArtifactValidationError('Experiment commitment conditions cannot be empty: ' + field)
    if remaining_microusd is not None and (checked['collection_cost_limit_microusd']
            + checked['analysis_review_reserve_microusd'] > remaining_microusd):
        raise ArtifactValidationError('Experiment allocation and reserve exceed the captured remaining budget.')
    return checked


def enabled(view):
    from .stage_checkpoints import effective_skill_specs, continued_skill_specs
    from .task_state import read_task_root
    from .store_v2 import ObjectRef
    # Historical native authorities allowed an opaque registry capsule. Such
    # capsules authorize no new feedback contract; live registry matching remains strict.
    specs = continued_skill_specs(view)
    if specs is None:
        raw = view.read_blob(ObjectRef.parse(read_task_root(view)['skill_capsule']))
        if not raw.lstrip().startswith(b'['):
            return False
    return any(spec['capability_id'] == 'proposal.experiment.design' and spec['skill_version'] in {'v8', 'v9', 'v10', 'v11', 'v12', 'v13', 'v14', 'v15', 'v16', 'v17'}
               for spec in (effective_skill_specs(view) if specs is None else specs))


def commitment_for_inputs(view, inputs):
    """Follow the immutable Policy-view binding, including on structural repairs."""
    digest = inputs.get('policy_view_sha256')
    if digest is None:
        return None
    matches = [view.read_object(ref) for _, ref in view.references('turn_decisions')
               if (view.read_object(ref).get('policy_view_ref') or {}).get('sha256') == digest]
    if len(matches) > 1:
        raise StateStoreError('Experiment commitment has ambiguous Policy provenance.')
    if not matches:
        return None
    turn = matches[0]
    selected = turn['selected_action']
    decision = turn['policy_decision'] or {}
    value = decision.get('experiment_commitment')
    if value is None:
        if selected.get('experiment_commitment_schema'):
            raise StateStoreError('Experiment lost its required Policy commitment.')
        return None
    if (canonical_sha256(turn['source_state_ref']) != inputs['scope_state_ref_sha256']
            or selected['experiment_scope'] != inputs['experiment_scope']):
        raise StateStoreError('Experiment commitment differs from its Policy state or scope.')
    from .store_v2 import ObjectRef
    policy_view = view.read_object(ObjectRef.parse(turn['policy_view_ref']))
    value = validate_commitment(value, remaining_microusd=policy_view['remaining_budget']['cost_microusd'])
    # These are the scientific inputs at the original decision, not mutable runtime defaults.
    return dict(commitment=value, turn_id=turn['turn_id'], source_state_ref=turn['source_state_ref'],
                policy_view_sha256=digest, experiment_scope=selected['experiment_scope'],
                materials=selected['commitment_materials'],
                **({'effective_budget': policy_view['effective_budget']} if 'effective_budget' in policy_view else {}))


def design_materials(context, node):
    from .research_capability_routing import execution_history
    if node['node_id'].startswith('node-proposal-w06-experiment-'):
        adjudications = [context.store.view.read_object(ref)
                        for _, ref in context.store.view.references('proposal_adjudications')]
        if len(adjudications) != 1:
            raise StateStoreError('W06 experimental allocation requires one adjudication.')
        return {key: adjudications[0][key] for key in ('candidate_sha256', 'method_sha256')}
    nodes = {row['node_id']: row for row in context.plan['nodes']}
    reviews = [row for row in execution_history(context.store)
        if row['skill_invocation']['plan_node_id'] in node['dependencies']
        and row['skill_invocation']['capability_id'] == 'analysis.result.review'
        and row['skill_result']['status'] == 'completed']
    if reviews:
        if len(reviews) != 1:
            raise StateStoreError('Experimental allocation has ambiguous result ancestry.')
        review = context.workspace.read_json(reviews[0]['skill_result']['outputs']['result_review_sha256'])
        card = context.workspace.read_json(review['execution_card_sha256'])
        return {key: card[key] for key in ('candidate_sha256', 'method_sha256')}
    ancestors, pending = set(), list(node['dependencies'])
    while pending:
        name = pending.pop()
        if name not in ancestors:
            ancestors.add(name)
            pending.extend(nodes[name]['dependencies'])
    methods = [row for row in execution_history(context.store)
               if row['skill_invocation']['plan_node_id'] in ancestors
               and row['skill_invocation']['capability_id'] == 'proposal.method.design'
               and row['skill_result']['status'] == 'completed']
    if not methods:
        raise StateStoreError('Experiment allocation lacks its selected candidate and method.')
    source = methods[-1]
    return dict(candidate_sha256=source['skill_invocation']['inputs']['candidate_sha256'],
                method_sha256=source['skill_result']['outputs']['method_sha256'])


def validate_bound_commitment(value):
    from .policy import _sha256, _identifier
    from .store_v2 import StateRef
    fields = {'commitment', 'turn_id', 'source_state_ref', 'policy_view_sha256', 'experiment_scope', 'materials'}
    if isinstance(value, dict) and 'effective_budget' in value:
        fields.add('effective_budget')
        from .effective_budget import validate_projection
        validate_projection(value['effective_budget'])
    if not isinstance(value, dict) or set(value) != fields:
        raise ArtifactValidationError('Bound experiment commitment fields differ.')
    validate_commitment(value['commitment'], remaining_microusd=(value['effective_budget']['remaining_budget']['cost_microusd']
        if 'effective_budget' in value else None))
    StateRef.parse(value['source_state_ref'])
    _identifier(value['turn_id'], 'Commitment turn')
    _sha256(value['policy_view_sha256'], 'Commitment Policy view')
    if value['experiment_scope'] not in {'exploratory', 'complete'}:
        raise ArtifactValidationError('Bound experiment scope is invalid.')
    if not isinstance(value['materials'], dict) or set(value['materials']) != {'candidate_sha256', 'method_sha256'}:
        raise ArtifactValidationError('Bound experiment scientific materials differ.')
    for digest in value['materials'].values():
        _sha256(digest, 'Commitment scientific material')
    return value
