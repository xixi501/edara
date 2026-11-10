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
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ReviewRequest
from edara.framework.research.reviews import Reviewer, run_bundle
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.loop import PolicyLoop
import json
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_plan_tree import PLAN_CONFIG
from tests.framework.test_research_versions import research, approve


class UpstreamRouteReviewer(FakeStageClient):
    def response(self, request):
        result = super().response(request)
        packet = request['packet']
        if request['role'] != 'reviewer' or packet.get('review_routing_protocol') != 'plan-repair-routing/v1':
            return result
        proposal = next(item for item in packet['upstream'] if item['kind'] == 'proposal')
        criterion = next(item for item in packet['required_criteria'] if item.startswith('rubric:'))
        item = result['items'][criterion]
        item.update({
            'verdict': 'partial',
            'reason': 'The Proposal validation commitment makes the current Plan impossible.',
            'required_changes': ['Revise the upstream validation commitment.'],
            'artifact_refs': ['packet:/upstream/0/payload/validation'],
        })
        item['rubric'].update({
            'level': 'major_gap',
            'applicability': 'current',
            'responsible_version': proposal['version_id'],
            'required_by': 'plan_to_execution',
            'verification_stage': 'design',
        })
        result['repair_routing'] = {'protocol': 'plan-repair-routing/v1', 'blockers': [{
            'criterion': criterion,
            'action': 'upstream_change',
            'responsible_version': proposal['version_id'],
            'affected_fields': ['validation'],
            'conflict_refs': [
                'packet:/upstream/0/payload/validation',
                'packet:/target/payload/analysis',
            ],
            'reason': 'The Proposal validation commitment makes the current Plan impossible.',
        }]}
        return result


def routed_plan_review(db, service, plan):
    reviewers = [Reviewer(
        'fixture-upstream-route',
        'fixture',
        'upstream-route-config',
        UpstreamRouteReviewer(db),
    )]
    policy = service.review_policy(
        plan['version_id'], reviewers=[reviewer.descriptor() for reviewer in reviewers])
    bundle = service.prepare_review(ReviewRequest(
        version_id=plan['version_id'],
        expected_head=plan['version_id'],
        expected_topic_contract_version=plan['topic_contract_version'],
        idempotency_key='review-upstream-route',
        mode='fake',
        execution_context=ExecutionContext(source='test', actor='operator'),
    ), policy)
    run_bundle(db, bundle['bundle_id'], reviewers)
    return service.eligibility(plan['version_id'])


def rejected_chain(db, service, contract, science):
    from tests.framework.test_stage_rubrics import adopt
    adopt(service, protocol='stage-rubrics/v7')
    plan, _ = chain(db, service, contract, science)
    routed_plan_review(db, service, plan)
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
        source = next(item for item in view['plan_reopen_candidates']
                      if item['target_version'] == proposal['version_id'])
        assert source['affected_fields'] == ['validation']
        decision = compile_selection(offer, choice(offer, proposal)).model_dump(mode='json')
        ResearchActions(None, db)._check(decision)
        invalid = deepcopy(decision)
        invalid['parameters']['reopen_basis']['trigger_ref'] = 'invented-finding'
        with pytest.raises(FrameworkError):
            ResearchActions(None, db)._check(invalid)
        assert service.get_version(proposal['version_id']) == before
        assert service.eligibility(plan['version_id']) == old_qualification
        assert RuntimeService(db.conn).budget() == budget


def test_plan_local_failure_never_becomes_an_upstream_candidate(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        approve(db, service, plan, overrides={'experimental_design': 'partial'})
        mandate = science.mandate()
        request = science.request_user_input({
            'status': 'needs_user_decision',
            'question': 'Adopt the candidate-driven evidence policy?',
            'reason': 'Explicit fixture policy authorization.',
            'expected_mandate_version': mandate['mandate_version'],
            'idempotency_key': 'candidate-policy-question-local',
        })
        science.respond(
            request['request_id'],
            expected_mandate_version=mandate['mandate_version'],
            idempotency_key='candidate-policy-answer-local',
            answer={'mandate_changes': {
                'evidence_search_policy': 'idea-first-evidence/v3',
                'require_supplementary_search': True,
            }},
        )
        view = snapshot(db.conn)
        assert view['plan_repair_routing']['priority_action'] == 'plan_local'
        assert not [item for item in view['plan_reopen_candidates']
                    if item['target_version'] == plan['payload']['proposal_version_id']]


def test_routed_upstream_change_is_selected_without_another_policy_call(research):
    class NoNewPolicy:
        def select(self, *args, **kwargs):
            raise AssertionError('A certified upstream route must not buy another Policy selection')

    with authorized(research) as (db, service, contract, science, _, execution):
        plan, proposal, _ = rejected_chain(db, service, contract, science)
        loop = PolicyLoop(
            db.path.parent,
            NoNewPolicy(),
            Dispatcher(db.path.parent, mode='fake'),
            mode='fake',
            budget_microusd=1_000_000,
            execution_id=execution['execution_id'],
            config=PLAN_CONFIG,
        )
        step = loop._step(0)
        decision = loop._choose(step, json.loads(step['observation_json']))
        assert decision.action == 'author_artifact'
        assert decision.target_version == proposal['version_id']
        assert decision.parameters['reopen_basis']['trigger_kind'] == 'review_finding'
        assert decision.parameters['reopen_basis']['affected_fields'] == ['validation']
        saved = db.fetchone(
            "SELECT action,status,decision_json FROM policy_steps WHERE step_id=?",
            (step['step_id'],),
        )
        assert saved['action'] == 'author_artifact' and saved['status'] == 'validated'
        assert json.loads(saved['decision_json']) == decision.model_dump(mode='json')
        from edara.framework.policy.author_review import verified_route
        assert verified_route(db.conn, step, decision.model_dump(mode='json'))
        with pytest.raises(FrameworkError, match='routing decision differs'):
            verified_route(db.conn, step, {
                **decision.model_dump(mode='json'),
                'target_version': 'tampered-version',
            })


def test_user_scope_route_blocks_plan_repair_upstream_and_delivery(research):
    class UserScopeReviewer(FakeStageClient):
        def response(self, request):
            result = super().response(request)
            packet = request['packet']
            criterion = next(item for item in packet['required_criteria']
                             if item.startswith('rubric:'))
            item = result['items'][criterion]
            item.update({
                'verdict': 'partial',
                'reason': 'The Topic question conflicts with the authorized public-only scope.',
                'required_changes': ['Resolve the user scope conflict before changing the Plan.'],
                'artifact_refs': ['packet:/target/payload/objective'],
            })
            item['rubric'].update({
                'level': 'major_gap',
                'applicability': 'current',
                'required_by': 'plan_to_execution',
                'verification_stage': 'design',
            })
            result['repair_routing'] = {'protocol': 'plan-repair-routing/v1', 'blockers': [{
                'criterion': criterion,
                'action': 'user_scope',
                'responsible_version': packet['target']['version_id'],
                'affected_fields': ['objective'],
                'conflict_refs': [
                    'packet:/topic/questions/0/question',
                    'packet:/target/payload/objective',
                ],
                'reason': 'The user question and current Plan objective conflict.',
            }]}
            return result

    with authorized(research) as (db, service, contract, science, _, execution):
        from tests.framework.test_stage_rubrics import adopt
        adopt(service, protocol='stage-rubrics/v7')
        plan, _ = chain(db, service, contract, science)
        reviewer = Reviewer(
            'fixture-user-scope',
            'fixture',
            'user-scope-config',
            UserScopeReviewer(db),
        )
        policy = service.review_policy(plan['version_id'], reviewers=[reviewer.descriptor()])
        bundle = service.prepare_review(ReviewRequest(
            version_id=plan['version_id'],
            expected_head=plan['version_id'],
            expected_topic_contract_version=plan['topic_contract_version'],
            idempotency_key='review-user-scope',
            mode='fake',
            execution_context=ExecutionContext(source='test', actor='operator'),
        ), policy)
        run_bundle(db, bundle['bundle_id'], [reviewer])
        science.advance_research_tree()
        view = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
        assert view['plan_repair_routing']['priority_action'] == 'user_scope'
        offers = offers_from_view(view)
        assert [offer for offer in offers if offer.enabled
                and offer.action == 'request_user_input']
        assert not [offer for offer in offers if offer.enabled
                    and offer.action == 'author_artifact'
                    and offer.artifact_kind == 'experiment_plan']
        assert not [offer for offer in offers if offer.enabled and offer.operation == 'reopen']
        assert not [offer for offer in offers if offer.enabled
                    and offer.action == 'conclude' and offer.operation == 'plan_delivered']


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
