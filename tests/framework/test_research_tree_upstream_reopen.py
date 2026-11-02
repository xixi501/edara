"""A broad research route can revise upstream without relaxing Plan-only grants."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.offers import offers_from_view, compile_selection
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.reopening import RESEARCH_PROTOCOL, UPSTREAM_PROTOCOL
from edara.framework.research.models import VersionRequest, ExecutionContext
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_versions import research, approve


def rejected_chain(db, service, contract, science):
    plan, _ = chain(db, service, contract, science)
    approve(db, service, plan, overrides={'experimental_design': 'partial'})
    mandate = science.mandate()
    request = science.request_user_input({'status': 'needs_user_decision',
        'question': 'Adopt the candidate-driven evidence policy?', 'reason': 'Explicit fixture policy authorization.',
        'expected_mandate_version': mandate['mandate_version'], 'idempotency_key': 'candidate-policy-question'})
    science.respond(request['request_id'], expected_mandate_version=mandate['mandate_version'],
        idempotency_key='candidate-policy-answer', answer={'mandate_changes': {
            'evidence_search_policy': 'idea-first-evidence/v3', 'require_supplementary_search': True}})
    view = snapshot(db.conn)
    proposal = service.get_version(plan['payload']['proposal_version_id'])
    return plan, proposal, view


def choice(offer, proposal):
    trigger = next(k for k, v in offer.catalog.items() if v['kind'] == 'design_trigger'
                   and v.get('trigger_kind') == 'review_finding' and v.get('target_version') == proposal['version_id'])
    return {'offer_id': offer.offer_id, 'reason': 'Resolve the saved independent downstream finding.',
        'research_task': {'problem_refs': [], 'evidence_refs': [k for k, v in offer.catalog.items() if v['kind'] == 'evidence'],
            'change': 'Specify a supported prospective scoring scope.', 'approach': 'Revise the affected upstream design.',
            'expected_information': 'An independently reviewable explicit design.',
            'reopen_basis': {'target_version': proposal['version_id'], 'trigger_kind': 'review_finding',
                'trigger_ref': trigger, 'affected_fields': ['validation'],
                'reason': 'The independent Plan review identifies an unresolved design definition.'}}}


def test_real_menu_and_dispatch_checks_allow_verified_upstream_reopen_without_changing_authority(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, proposal, view = rejected_chain(db, service, contract, science)
        assert view['qualified_reopen_protocol'] == RESEARCH_PROTOCOL
        assert view['upstream_reopen_protocol'] == UPSTREAM_PROTOCOL
        before = deepcopy(service.get_version(proposal['version_id']))
        old_qualification = service.eligibility(plan['version_id'])
        budget = RuntimeService(db.conn).budget()
        offer = next(o for o in offers_from_view(view) if o.operation == 'reopen' and o.target_version == proposal['version_id'])
        assert offer.enabled, offer.blocking_reasons
        decision = compile_selection(offer, choice(offer, proposal)).model_dump(mode='json')
        ResearchActions(None, db)._check(decision)
        invalid = deepcopy(decision)
        invalid['parameters']['reopen_basis']['trigger_ref'] = 'invented-finding'
        with pytest.raises(FrameworkError):
            ResearchActions(None, db)._check(invalid)
        assert service.get_version(proposal['version_id']) == before
        assert service.eligibility(plan['version_id']) == old_qualification
        assert RuntimeService(db.conn).budget() == budget


def test_revised_upstream_requires_new_review_and_keeps_old_plan_ineligible(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        approve(db, service, plan, overrides={'experimental_design': 'partial'})
        proposal = service.get_version(plan['payload']['proposal_version_id'])
        revised = service.create_version(VersionRequest(artifact_id=proposal['artifact_id'], kind='proposal',
            expected_head=proposal['version_id'], topic_contract_version=contract['version_id'],
            dependency_version_ids=tuple(d['version_id'] for d in proposal['dependencies']),
            payload={**proposal['payload'], 'validation': ['A revised explicit scoring definition.']},
            idempotency_key='review-required-upstream-revision', reason='Resolve the independent downstream finding.',
            execution_context=ExecutionContext(source='test', actor='author')))
        assert service.eligibility(revised['version_id'])['qualification'] != 'eligible'
        science.advance_research_tree()
        assert not science.mandate().get('plan_proposal_version_id')
        assert any(o.enabled and o.action == 'review_version' and o.target_version == revised['version_id']
                   for o in offers_from_view(snapshot(db.conn)))
        approve(db, service, revised)
        science.advance_research_tree()
        assert science.mandate()['plan_proposal_version_id'] == revised['version_id']
        assert service.eligibility(plan['version_id'])['qualification'] != 'eligible'


@pytest.mark.parametrize('defect', ['old_projection', 'plan_only_mandate', 'no_tree', 'inactive_target', 'no_new_source', 'unqualified_target'])
def test_upstream_exception_does_not_expand_old_or_narrow_authority(research, defect):
    with authorized(research) as (db, service, contract, science, _, _):
        _, proposal, view = rejected_chain(db, service, contract, science)
        if defect == 'old_projection':
            view.pop('upstream_reopen_protocol')
        elif defect == 'plan_only_mandate':
            view['mandate']['allowed_artifact_kinds'] = ['experiment_plan']
        elif defect == 'no_tree':
            view.pop('research_tree')
        elif defect == 'inactive_target':
            view['research_tree']['active_version_ids'].remove(proposal['version_id'])
        elif defect == 'no_new_source':
            view['plan_reopen_candidates'] = []
        elif defect == 'unqualified_target':
            next(v for v in view['research']['artifacts'] if v['version_id'] == proposal['version_id'])['eligibility']['qualification'] = 'ineligible'
        assert not any(o.enabled and o.operation == 'reopen' and o.target_version == proposal['version_id']
                       for o in offers_from_view(view))
