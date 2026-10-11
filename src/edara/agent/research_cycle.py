"""Continuous research rules selected by the run's frozen configuration."""
import json
from datetime import datetime, timezone
from collections.abc import Mapping

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256
from .api_analysis import validate_review
from .store_v2 import ObjectRef, StateStoreError
from .task_state import read_task_root

CONFIG_SCHEMA = 'edara.research-cycle-config/v1'
CYCLE_SCHEMA = 'edara.research-cycle/v1'
LEGACY_CYCLE_FIELDS = frozenset({
    'schema_version', 'cycle_id', 'source_state_ref',
    'parent_primary_execution_sha256', 'parent_result_review_sha256',
    'parent_execution_card_sha256', 'action', 'reason', 'next_objective',
    'preserved_prefix', 'invalidated_suffix', 'execution_status', 'paper_status',
    'created_at',
})
CYCLE_FIELDS = LEGACY_CYCLE_FIELDS | {'completion_conditions'}
CYCLE_ACTIONS = frozenset({
    'repair', 'revise_proposal', 'supplement_evidence', 'expand_experiment',
    'prepare_paper', 'stop', 'close_direction', 'switch_direction',
})
CONTINUATION_ACTIONS = frozenset({
    'repair', 'revise_proposal', 'supplement_evidence', 'expand_experiment',
    'prepare_paper', 'close_direction', 'switch_direction',
})


def _content_id(prefix, body):
    return prefix + '-' + canonical_sha256(body)


def _sha(value, label):
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ArtifactValidationError(f'{label} must be a sha256.')
    return value


def _utc(value):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ArtifactValidationError('Research cycle timestamp is invalid.')


def validate_cycle_record(value):
    if not isinstance(value, Mapping):
        raise ArtifactValidationError('Research cycle record fields are invalid.')
    fields = CYCLE_FIELDS if 'completion_conditions' in value else LEGACY_CYCLE_FIELDS
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != CYCLE_SCHEMA:
        raise ArtifactValidationError('Research cycle record fields are invalid.')
    from .store_v2 import StateRef
    StateRef.parse(value['source_state_ref'])
    for key in ('parent_primary_execution_sha256','parent_result_review_sha256','parent_execution_card_sha256'):
        _sha(value[key], key)
    if value['action'] not in CYCLE_ACTIONS:
        raise ArtifactValidationError('Research cycle action is invalid.')
    for key in ('reason','execution_status','paper_status'):
        if not isinstance(value[key], str) or not value[key].strip():
            raise ArtifactValidationError(f'Research cycle {key} is invalid.')
    if value['next_objective'] is not None and (not isinstance(value['next_objective'], str) or not value['next_objective'].strip()):
        raise ArtifactValidationError('Research cycle objective is invalid.')
    if value['action'] in CONTINUATION_ACTIONS and value['next_objective'] is None:
        raise ArtifactValidationError('Continuing research requires a concrete objective.')
    conditions = value.get('completion_conditions')
    if conditions is not None:
        if (not isinstance(conditions, list)
                or any(not isinstance(item, str) or not item.strip() for item in conditions)):
            raise ArtifactValidationError('Research cycle completion conditions are invalid.')
        if value['action'] in CONTINUATION_ACTIONS and not conditions:
            raise ArtifactValidationError(
                'Continuing research requires completion conditions.'
            )
    for key in ('preserved_prefix','invalidated_suffix'):
        if not isinstance(value[key], list) or any(_sha(item, key) is None for item in value[key]):
            raise ArtifactValidationError(f'Research cycle {key} is invalid.')
    _utc(value['created_at'])
    body = {key: value[key] for key in fields if key != 'cycle_id'}
    if value['cycle_id'] != _content_id('research-cycle', body):
        raise ArtifactValidationError('Research cycle identity differs from its content.')
    return dict(value)


def build_cycle_record(*, source_state_ref, result_review, action, reason, next_objective,
                       preserved_prefix=(), invalidated_suffix=(), completion_conditions=(),
                       created_at=None):
    """Bind a Policy revision to the reviewed analysis without changing it."""
    result_review = validate_review(result_review)
    result_sha = result_review['primary_execution_sha256']
    card_sha = result_review['execution_card_sha256']
    conditions = list(completion_conditions)
    if not conditions and action in CONTINUATION_ACTIONS:
        conditions = [f"Complete the bounded follow-up: {next_objective}"]
    body = dict(schema_version=CYCLE_SCHEMA, source_state_ref=dict(source_state_ref),
        parent_primary_execution_sha256=_sha(result_sha, 'parent analysis'),
        parent_result_review_sha256=canonical_sha256(result_review),
        parent_execution_card_sha256=_sha(card_sha, 'parent execution card'), action=action,
        reason=reason, next_objective=next_objective,
        preserved_prefix=list(preserved_prefix), invalidated_suffix=list(invalidated_suffix),
        completion_conditions=conditions,
        execution_status='pending', paper_status='pending',
        created_at=created_at or datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
    return validate_cycle_record({**body, 'cycle_id': _content_id('research-cycle', body)})


def build_cycle_record_for_action(view, selected_action, *, created_at, policy_decision=None):
    """Build the atomic W08 record for a selected result-follow-up action."""
    from .result_action_intent import resolved_action
    selected_action = resolved_action(selected_action, policy_decision)
    review_sha = selected_action.get('cycle_parent_result_review_sha256')
    cycle_action = selected_action.get('cycle_action')
    if review_sha is None or cycle_action is None:
        return None
    context = committed_result_review(view)
    if context is None or context['review_sha256'] != review_sha:
        raise StateStoreError('Research cycle parent result review is not committed.')
    review = context['review']
    record = build_cycle_record(
        source_state_ref=view.state_ref.as_dict(),
        result_review=review,
        action=cycle_action,
        reason=str(selected_action.get('cycle_reason') or selected_action.get('description') or cycle_action),
        next_objective=selected_action.get('next_objective'),
        preserved_prefix=selected_action.get('cycle_preserved_prefix', ()),
        invalidated_suffix=selected_action.get('cycle_invalidated_suffix', ()),
        completion_conditions=selected_action.get('cycle_completion_conditions', ()),
        created_at=created_at,
    )
    return record


def review_followup_intent(view, review_sha256, *, source_state_ref=None, before_sequence=None):
    """Bind a downstream review to the committed Policy purpose, not a node label."""
    matches = [validate_cycle_record(view.read_object(ref))
               for _, ref in view.references('research_cycles')
               if view.read_object(ref)['parent_result_review_sha256'] == review_sha256]
    if source_state_ref is not None:
        matches=[r for r in matches if r['source_state_ref']==source_state_ref]
    if before_sequence is not None:
        matches=[r for r in matches if r['source_state_ref']['sequence']<=before_sequence]
    if not matches:
        return None
    # A result may first request evidence and later select a revision. Each
    # actual consumer sees the latest committed intent at its fixed view;
    # an experiment commitment additionally pins its exact decision StateRef.
    matches.sort(key=lambda r:r['source_state_ref']['sequence'])
    if len(matches)>1 and matches[-1]['source_state_ref']==matches[-2]['source_state_ref']:
        raise StateStoreError('Result review has ambiguous follow-up intentions.')
    record = matches[-1]
    result = {key: record[key] for key in ('cycle_id', 'source_state_ref',
        'parent_result_review_sha256', 'action', 'reason', 'next_objective',
        'preserved_prefix', 'invalidated_suffix')}
    result['completion_conditions'] = record.get('completion_conditions')
    return result


def committed_result_review(view):
    """Return the latest committed result review with its frozen execution card."""
    from .api_analysis_skills import RESULT_REVIEW
    from .execution_state import read_skill_executions
    from .proposal_contracts import validate_complete_execution_card

    reviews = [
        item for item in read_skill_executions(view)
        if item['skill_invocation']['capability_id'] == RESULT_REVIEW
        and item['skill_result']['status'] == 'completed'
    ]
    if not reviews:
        return None
    source = reviews[-1]
    review_sha = source['skill_result']['outputs']['result_review_sha256']
    ref = view.reference('research_artifacts', review_sha)
    if ref is None:
        raise StateStoreError('Committed result review is missing from research artifacts.')
    review = validate_review(view.read_object(ref))
    card_ref = view.reference('research_artifacts', review['execution_card_sha256'])
    if card_ref is None:
        raise StateStoreError('Result review execution card is not committed.')
    card = validate_complete_execution_card(view.read_object(card_ref))
    return {
        'review_sha256': review_sha,
        'review': review,
        'execution_card': card,
    }


def paper_ready(view, context=None):
    """Return whether a committed result may expose the paper route."""
    context = committed_result_review(view) if context is None else context
    if context is None:
        return False
    review = context['review']
    if (review['scientifically_valid'] is not True or review['issues']
            or not review['conclusions']):
        return False
    if review['outcome'] == 'inconclusive' and not review['limitations']:
        return False
    from .research_revision import pending_requests
    if pending_requests(view):
        return False
    from .proposal_contracts import EXPERIMENT_PLAN_SCHEMA, validate_complete_execution_card, validate_experiment_plan
    try:
        card = validate_complete_execution_card(context['execution_card'])
    except (ArtifactValidationError, KeyError, TypeError):
        return False
    # A paper must retain the complete proposal-to-execution chain.  Checking
    # these references here prevents a valid-looking result review from
    # exposing a paper route after its proposal objects were pruned or lost.
    chain = {
        'candidate_sha256': card['candidate_sha256'],
        'method_sha256': card['method_sha256'],
        'experiment_plan_sha256': card['experiment_plan_sha256'],
        'evidence_view_sha256': card['evidence_view_sha256'],
    }
    for sha in chain.values():
        if view.reference('research_artifacts', sha) is None:
            return False
    plan_ref = view.reference('research_artifacts', card['experiment_plan_sha256'])
    try:
        plan = validate_experiment_plan(view.read_object(plan_ref))
    except (ArtifactValidationError, KeyError, TypeError, StateStoreError):
        return False
    scope_keys = {
        'experiment_scope', 'scope_reason', 'upgrade_conditions',
        'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256',
    }
    card_scope = scope_keys & set(card)
    if card_scope:
        if card_scope != scope_keys or plan.get('schema_version') not in {EXPERIMENT_PLAN_SCHEMA,'edara.experiment-plan/v2'}:
            return False
        if any(card[key] != plan[key] for key in scope_keys):
            return False
    for key in ('execution_card_sha256', 'collection_sha256',
                'analysis_plan_sha256', 'primary_execution_sha256',
                'verification_sha256'):
        if view.reference('research_artifacts', review[key]) is None:
            return False
    return True


def result_review_policy_input(view, *, completion_conditions=()):
    """Project a committed result into the compact task-level Policy input."""
    context = committed_result_review(view)
    if context is None:
        return None
    review = context['review']
    return {
        'review_sha256': context['review_sha256'],
        'scientifically_valid': review['scientifically_valid'],
        'outcome': review['outcome'],
        'conclusions': list(review['conclusions']),
        'limitations': list(review['limitations']),
        'issues': list(review['issues']),
        'execution_card': context['execution_card'],
        'completion_conditions': [str(item) for item in completion_conditions],
    }


def validate_cycle_config(value):
    from .first_result_boundary import CONFIG as FIRST_RESULT_CONFIG
    if value == FIRST_RESULT_CONFIG:
        return dict(value)
    if not isinstance(value, dict) or value != {
            'schema_version': CONFIG_SCHEMA, 'completion': 'policy_stop'}:
        raise StateStoreError('Continuous research requires the versioned Policy-stop contract.')
    return dict(value)


def continuous_research(view):
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    setting = config.get('research_cycle')
    if setting is None:
        return False
    validate_cycle_config(setting)
    return True


def can_finish_research(view, *, plan):
    """Check the active analysis or paper output before Policy proposes finish."""
    from .execution_state import read_skill_executions
    from .paper_phase import paper_configured, validate_paper_export
    verified = {node['node_id'] for node in plan['nodes'] if node['state'] == 'verified'}
    capability = 'paper.export' if paper_configured(view) else 'analysis.result.review'
    completed = [execution for execution in read_skill_executions(view)
                 if execution['skill_invocation']['capability_id'] == capability
                 and execution['skill_invocation']['plan_node_id'] in verified
                 and execution['skill_result']['status'] == 'completed']
    if not completed:
        return False
    output = completed[-1]['skill_result']['outputs']
    sha = output['paper_export_sha256' if capability == 'paper.export' else 'result_review_sha256']
    ref = view.reference('research_artifacts', sha)
    if ref is None:
        raise StateStoreError('Research completion lacks its committed output.')
    value = view.read_object(ref)
    if capability == 'paper.export':
        validate_paper_export(value)
        return True
    return validate_review(value)['scientifically_valid']
