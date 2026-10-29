"""Plan-only actions bind one Proposal, real RQs and one independently reviewed Plan."""
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.action_contract import INPUT_CONTRACT, binding_errors, decision_diagnostics
from edara.framework.policy.offers import offers_from_view, offer_to_decision
from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
from edara.framework.research.policy import LIGHT_POLICY, PLAN_POLICY


def plan_view():
    return {'offer_contract_version': INPUT_CONTRACT, 'review_policy_version': PLAN_POLICY,
        'observation_id': 'observation-current', 'scientific_snapshot_token': 'snapshot-current',
        'mandate': {'version_id': 'mandate-plan', 'active': True, 'target_stage': 'experiment_plan',
            'plan_proposal_version_id': 'proposal-current',
            'allowed_actions': ['inspect', 'author_artifact', 'review_version', 'conclude', 'request_user_input'],
            'allowed_artifact_kinds': ['experiment_plan']},
        'budget': {'remaining_microusd': 100_000},
        'research': {'topic_contract': {'version_id': 'contract-current', 'payload': {
            'scope_rq_ids': ['rq-a', 'rq-b'], 'questions': [{'rq_id': 'rq-a', 'question': 'The prospective contrast?'},
                                                       {'rq_id': 'rq-b', 'question': 'Another question?'}]}},
            'artifacts': [{'version_id': 'proposal-current', 'artifact_id': 'proposal', 'kind': 'proposal',
                'payload': {'title': 'A qualified prospective design', 'rq_coverage': {'rq-a': 'A bounded contrast.'}},
                'dependencies': [], 'eligibility': {'qualification': 'eligible', 'review_completed': True,
                    'review_bundle_id': 'proposal-review', 'required_reviewer_count': 3, 'completed_reviewer_count': 3}}]},
        'families': [{'family_id': 'family', 'version_ids': ['proposal-current']}],
        'problems': [{'problem_id': 'problem-a', 'question': 'Specify the bounded implementation design.'}],
        'evidence': [{'evidence_id': 'evidence-a', 'claim': 'A localized observation motivates the contrast.'}],
        'run_requirements': {'required': False, 'completed': True}}


def selected(offer):
    refs = {item['id']: alias for alias, item in offer.catalog.items()}
    return {'offer_id': offer.offer_id, 'reason': 'Specify the exact qualified Proposal for a bounded test.',
        'research_task': {'problem_refs': [refs['problem-a']], 'evidence_refs': [refs['evidence-a']],
            'approach': 'Specify the variables, measurement and prospective comparison.',
            'expected_information': 'A reviewable executable design, without running it.',
            'change': 'Translate the authorized prospective contrast into an ExperimentPlan.',
            'target_rq_refs': [refs['rq-a']]}}


def test_plan_author_schema_compiler_and_consumer_share_exact_rq_scope():
    view = plan_view()
    offer = next(o for o in offers_from_view(view) if o.action == 'author_artifact')
    choice = selected(offer)
    assert offer.enabled and offer.artifact_kind == 'experiment_plan'
    assert offer.parent_versions == ('proposal-current',)
    assert Draft202012Validator(offer.task_schema).is_valid(choice['research_task'])
    decision = offer_to_decision(offer, choice)
    assert decision.parameters['target_rq_ids'] == ['rq-a']
    assert decision.parameters['allowed_target_rq_ids'] == ['rq-a']
    assert decision.evidence_refs == ('evidence-a',)
    assert decision_diagnostics(decision, view) == []
    refs = {item['id']: alias for alias, item in offer.catalog.items()}
    for wrong in (refs['rq-b'], refs['evidence-a']):
        bad = deepcopy(choice); bad['research_task']['target_rq_refs'] = [wrong]
        assert not Draft202012Validator(offer.task_schema).is_valid(bad['research_task'])
        with pytest.raises(FrameworkError):
            offer_to_decision(offer, bad)
    forged = decision.model_copy(update={'parameters': {**decision.parameters, 'target_rq_ids': ['rq-b']}})
    assert any(d['code'] == 'plan_rq_scope_invalid' for d in decision_diagnostics(forged, view))


@pytest.mark.parametrize('defect', ['unqualified', 'different_proposal', 'no_rqs', 'wrong_policy'])
def test_plan_authoring_does_not_expand_proposal_or_review_authority(defect):
    view = plan_view()
    if defect == 'unqualified': view['research']['artifacts'][0]['eligibility']['qualification'] = 'ineligible'
    if defect == 'different_proposal': view['mandate']['plan_proposal_version_id'] = 'absent-proposal'
    if defect == 'no_rqs': view['research']['artifacts'][0]['payload'].pop('rq_coverage')
    if defect == 'wrong_policy': view['review_policy_version'] = LIGHT_POLICY
    offers = offers_from_view(view)
    assert not any(o.enabled and o.action == 'author_artifact' for o in offers)
    assert not any(o.enabled and o.action in {'execute_experiment', 'implement_experiment', 'prepare_resources'} for o in offers)


def add_plan(view, *, qualified=False):
    plan = {'version_id': 'plan-current', 'artifact_id': 'plan', 'kind': 'experiment_plan',
        'payload': {'title': 'A bounded prospective Plan', 'proposal_version_id': 'proposal-current', 'rq_ids': ['rq-a']},
        'dependencies': [{'version_id': 'proposal-current', 'kind': 'proposal'}],
        'eligibility': {'qualification': 'eligible' if qualified else 'undetermined',
            'review_completed': qualified, 'review_policy_version': PLAN_POLICY,
            'required_reviewer_count': 1, 'completed_reviewer_count': int(qualified)}}
    view['research']['artifacts'].append(plan)
    view['families'][0]['version_ids'].append(plan['version_id'])
    return plan


def test_saved_plan_has_review_and_no_old_proposal_completion():
    view = plan_view(); plan = add_plan(view)
    offers = offers_from_view(view)
    assert any(o.enabled and o.action == 'review_version' and o.target_version == plan['version_id'] for o in offers)
    assert not any(o.operation in {'design_ready', 'proposal_reviewed'} for o in offers)
    assert not any(o.enabled and o.operation == 'plan_reviewed' for o in offers)
    view['pending_author_reviews'] = [{'version_id': plan['version_id']}]
    assert not any(o.enabled and o.action == 'author_artifact' for o in offers_from_view(view))


def test_plan_completion_requires_exact_single_review_and_qualified_plan():
    view = plan_view(); plan = add_plan(view, qualified=True)
    view['run_requirements'].update(disposition_contract='search-dispositions/groups-v1', completed=True)
    offer = next(o for o in offers_from_view(view) if o.operation == 'plan_reviewed')
    assert offer.enabled
    assert 'search_dispositions' not in offer.task_schema['properties']
    assert 'search_disposition_inputs' not in offer.parameters
    decision = offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Deliver the independently reviewed Plan.',
        'research_task': {'scope': 'Plan only, without experimental execution.', 'limitations': ['No experimental results exist.']}})
    assert decision.parameters['status'] == 'plan_reviewed'
    assert decision.parameters['search_dispositions'] == []
    for field, value in [('qualification', 'ineligible'), ('review_completed', False),
                         ('required_reviewer_count', 3), ('review_policy_version', LIGHT_POLICY)]:
        changed = deepcopy(view); changed['research']['artifacts'][-1]['eligibility'][field] = value
        assert 'plan_review_incomplete' in binding_errors('conclude', None, 'plan_reviewed', plan['version_id'], (), changed)
    plan['payload']['proposal_version_id'] = 'foreign-proposal'
    assert 'plan_proposal_binding_mismatch' in binding_errors('review_version', None, '', plan['version_id'], (), view)


def test_old_design_observation_and_request_keep_their_frozen_menu():
    import json
    view = plan_view(); view['review_policy_version'] = LIGHT_POLICY
    view['mandate'].update(target_stage='proposal', allowed_artifact_kinds=['idea', 'method', 'proposal'])
    view['mandate'].pop('plan_proposal_version_id')
    original = deepcopy(view); offers = offers_from_view(view)
    assert any(o.operation == 'proposal_reviewed' for o in offers)
    assert not any(o.artifact_kind == 'experiment_plan' or o.operation == 'plan_reviewed' for o in offers)
    saved = {'user': json.dumps(selection_packet(offers, view))}
    verify_saved_selection(saved, offers_from_view(view), view)
    assert view == original
