"""Deterministic readiness of one exact reviewed card; no live ledger reads."""
from __future__ import annotations

from .store_v2 import ObjectRef, StateStoreError
from .skill_contracts import canonical_sha256

SCHEMA = 'edara.design-readiness/v1'


def report(view, design):
    from .native_proposal_state import derive_proposal_completion
    from .proposal_contracts import validate_complete_execution_card, compile_complete_execution_card
    from .plan_state import read_plan
    from .research_revision import pending_requests
    from .execution_preflight import execution_preflight, frozen_subject_config, retained_request_keys
    from .experiment_commitment import commitment_for_inputs
    from .effective_budget import budget_arguments
    from .stage_boundary import oracle_diagnostic

    result = dict(schema_version=SCHEMA, source_state_ref=view.state_ref.as_dict(),
        execution_card_sha256=None if design is None else design['execution_card_sha256'],
        experiment_sha256=None, oracle=None, preflight=None, budget_snapshot_ref=None,
        dependency_states={}, pending_revision_ids=[], subject_call_count=len(view.references('subject_calls')),
        issues=[], ready=False)
    def block(kind, **details):
        result['issues'].append(dict(kind=kind, **details))
    if design is None:
        block('reviewed_design_unavailable')
        return result
    # Retain the existing unique independent Review, issue-ledger and material checks.
    try:
        completion = derive_proposal_completion(view)
    except StateStoreError as error:
        block('reviewed_design_invalid', message=str(error))
        return result
    card_ref = ObjectRef.parse(completion['material_refs']['execution_card'])
    producer_ref = view.reference('executions', design['execution_id'])
    if (producer_ref is None or card_ref.sha256 != design['execution_card_sha256']
            or view.reference('research_artifacts', card_ref.sha256) != card_ref
            or producer_ref.as_dict() != design['producer_ref']):
        block('reviewed_card_binding_mismatch')
        return result
    card = validate_complete_execution_card(view.read_object(card_ref))
    from .preparation_planning import blockers
    for missing in blockers(view,'proposal.execution_card.compile',{'execution_card_sha256':card_ref.sha256}):
        block('preparation_dependency_unmet', **missing)
    experiment_ref = view.reference('research_artifacts', card['experiment_plan_sha256'])
    if experiment_ref is None:
        block('reviewed_experiment_unavailable')
        return result
    experiment = view.read_object(experiment_ref)
    result['experiment_sha256'] = canonical_sha256(experiment)
    expected_card = compile_complete_execution_card(candidate_sha256=card['candidate_sha256'],
        method_sha256=card['method_sha256'], evidence_view_sha256=card['evidence_view_sha256'],
        experiment_plan=experiment)
    if result['experiment_sha256'] != card['experiment_plan_sha256'] or expected_card != card:
        block('reviewed_experiment_card_mismatch')
        return result
    from .execution_state import read_skill_execution
    producer = read_skill_execution(view, producer_ref)
    nodes = {node['node_id']: node for node in read_plan(view)['nodes']}
    pending = [producer['skill_invocation']['plan_node_id']]
    while pending:
        key = pending.pop()
        if key in result['dependency_states']:
            continue
        node = nodes.get(key)
        result['dependency_states'][key] = None if node is None else node['state']
        if node is None or node['state'] != 'verified':
            block('design_dependency_not_verified', node_id=key)
        if node is not None:
            pending.extend(node['dependencies'])
    result['pending_revision_ids'] = sorted(row['request_id'] for row in pending_requests(view))
    if result['pending_revision_ids']:
        block('scientific_revision_pending')
    result['oracle'] = oracle_diagnostic(card)
    if result['oracle'].get('supported') is not True:
        block('oracle_unsupported', reason=result['oracle'].get('reason'))
    config = frozen_subject_config(view)
    commitment = commitment_for_inputs(view, experiment)
    arguments = budget_arguments(view, experiment)
    projection = arguments.get('effective_budget')
    if card.get('execution_target') == 'subject_api':
        if config is None:
            block('subject_configuration_unavailable')
        if commitment is None:
            block('experiment_commitment_unavailable')
        if projection is None:
            block('budget_authority_unavailable')
    if projection is not None:
        result['budget_snapshot_ref'] = projection['snapshot_ref']
        # A response settled after the last capture makes that budget stale.
        ref = ObjectRef.parse(projection['snapshot_ref'])
        captures = [view.version_sequence('effective_budgets', key)
            for key, current in view.references('effective_budgets') if current == ref]
        capture_sequence = max(captures, default=-1)
        if any(view.version_sequence(collection, key) > capture_sequence
               for collection in ('model_calls', 'subject_calls') for key, _ in view.references(collection)):
            block('budget_refresh_required')
    reused, retained_issues = retained_request_keys(view, card)
    preflight = execution_preflight(experiment, subject_config=config,
        reusable_request_keys=reused, experiment_commitment=commitment, **arguments)
    result['preflight'] = preflight
    if preflight.get('experiment_sha256') != card['experiment_plan_sha256']:
        block('preflight_experiment_mismatch')
    for issue in [*preflight['issues'], *retained_issues]:
        if issue.get('blocks') in {'design', 'collection'}:
            block('execution_preflight_blocked', diagnostic=issue)
    if card.get('execution_target') == 'subject_api' and preflight['estimated_new_cost_microusd'] is None:
        block('experiment_cost_unavailable')
    result['ready'] = not result['issues']
    return result


def refreshable(value):
    """Avoid repeated captures while a scientific or capability blocker persists."""
    budget = {'budget_refresh_required', 'budget_authority_unavailable'}
    return all(issue['kind'] in budget or (issue['kind'] == 'execution_preflight_blocked'
        and issue['diagnostic']['kind'].startswith('remaining_plan_')) for issue in value['issues'])


def preserves_existing_release(value):
    """Ongoing cost/response accounting does not revoke an existing authorization.

    The existing Subject admission and recovery paths still enforce funds and
    outcomes. Scientific revisions and design/capability defects remain blockers
    for new requests; this never alters an in-flight request or historical grant.
    """
    for issue in value['issues']:
        if issue['kind'] == 'budget_refresh_required':
            continue
        if issue['kind'] == 'execution_preflight_blocked':
            kind = issue['diagnostic']['kind']
            if kind.startswith('remaining_plan_') or kind in {'subject_response_pending', 'retained_subject_failure'}:
                continue
        return False
    return True
