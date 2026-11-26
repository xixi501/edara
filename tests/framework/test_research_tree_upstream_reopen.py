"""A broad research route can revise upstream without relaxing Plan-only grants."""
from contextlib import contextmanager
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, inherited_execution_context
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_tree as tree, tree_store
from edara.framework.policy.plan_revision import LOCKED_FIELDS
from edara.framework.policy.reopening import RESEARCH_PROTOCOL, UPSTREAM_PROTOCOL, candidates, upstream_reopen
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.tree_engine import (
    TreePipelineEngine,
    build_world_state_summary,
    compute_stage_dependency_digest,
)
from edara.framework.research import repair_routing, rubrics
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext, ReviewRequest, VersionRequest
from edara.framework.research.policy import LIGHT_POLICY, active_policy
from edara.framework.research.reviews import Reviewer, run_bundle
from tests.framework.experiment_fixture import make_version
from tests.framework.test_research_dfs import idea, method
from tests.framework.test_research_versions import approve, research

PLAN_CONFIG = {
    'mode': 'fake',
    'policy_protocol': 'research/offers-v2',
    'authorization_scope': 'research_plan',
    'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'},
}


def _adopt(service, key='restore-canonical-rubric', *, protocol=rubrics.LEGACY_PROTOCOL):
    preview = service.review_policy_preview(active_policy(service.conn), rubric_policy=protocol)
    return service.apply_review_policy(
        preview,
        idempotency_key=key,
        execution_context=ExecutionContext(source='test', actor='explicit-human-rubric-choice'),
    )


def _plan_author_output(packet, payload):
    if packet.get('author_contract_version') not in {'experiment-plan-design/v3', 'experiment-plan-design/v4'}:
        return payload
    value = deepcopy(payload)
    value['resource_requirements'] = {'model_api': [], 'compute': [], 'access': []}
    value.pop('design_contract', None)
    if packet.get('base_version_id'):
        return {
            'base_version_id': packet['base_version_id'],
            'replacements': {k: v for k, v in value.items() if k not in LOCKED_FIELDS and v != packet['target'].get(k)},
            'reason': 'Resolve the exact independently reviewed design findings.',
        }
    return value


class _PlanAuthor(FakeStageClient):
    def response(self, packet):
        proposal = next(p for p in packet['upstream'] if p['kind'] == 'proposal')
        payload = {
            'proposal_version_id': proposal['version_id'],
            'mandate_version': packet['mandate_version'],
            'rq_ids': packet['experimental_materials']['target_rq_ids'],
            'purpose': 'feasibility',
            'objective': 'Measure the delegated prospective contrast using declared observation units.',
            'hypothesis': 'The declared comparison changes the observed outcome.',
            'alternative_explanations': ['An allocation imbalance explains the contrast.'],
            'conditions': ['baseline', 'candidate'],
            'falsification': 'No difference across the declared paired units.',
            'independent_unit': 'case',
            'sampling_plan': 'Use every predeclared case exactly once per condition.',
            'sample_size_rationale': 'Two controlled cases test feasibility without a population claim.',
            'units': ['case-a', 'case-b'],
            'randomization': 'A fixed disclosed seed assigns order.',
            'seeds': [41],
            'protocol': [{'node_id': 'contrast', 'kind': 'compute', 'purpose': 'Compute the declared contrast.'}],
            'data': [],
            'analysis': {
                'estimand': 'The mean paired contrast over the declared cases.',
                'metrics': ['mean_contrast'],
                'independent_unit': 'case',
                'aggregation': 'Mean paired difference.',
                'missing_rule': 'error',
                'exclusion_rules': [],
                'uncertainty_method': 'Report both case outcomes.',
                'interpretation_rules': ['Feasibility supports no population-level conclusion.'],
            },
            'resource_requirements': {'backend': 'fixture', 'timeout_seconds': 5},
            'stop_conditions': ['Stop at the declared time bound or malformed output.'],
            'decision_rules': ['A failed known-answer check requires technical investigation.'],
            'limitations': ['This is a bounded engineering fixture, not scientific validation.'],
        }
        return _plan_author_output(packet, payload)


@contextmanager
def authorized(research, *, required=False):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light',
        execution_context={'source': 'test', 'actor': 'bootstrap'},
    )
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'], require_supplementary_search=required)
    with execution_scope(db, kind='policy', config=PLAN_CONFIG, budget_microusd=1_000_000) as execution:
        mandate = science.configure_research_tree(PLAN_CONFIG, execution['execution_id'])
        yield db, service, contract, science, mandate, execution


def chain(db, service, contract, science):
    preferred = idea(service, contract, 'preferred')
    sibling = idea(service, contract, 'untouched')
    tree.sync(db.conn)
    tree.activate(
        db.conn,
        preferred['version_id'],
        reason='Prioritize one scientific route',
        priority=[preferred['version_id'], sibling['version_id']],
        idempotency_key='focus',
    )
    approve(db, service, preferred)
    chosen = method(service, contract, preferred, 'method')
    approve(db, service, chosen)
    proposal = make_version(
        service,
        contract,
        'proposal',
        {
            'title': 'A prospective bounded comparison',
            'problem': 'The contrast has not been measured.',
            'gap': 'No controlled comparison exists.',
            'idea': 'Measure the declared contrast.',
            'method': ['Measure each independent unit.'],
            'validation': ['Report every declared observation.'],
            'rq_coverage': {'rq-1': 'direct'},
        },
        [chosen['version_id']],
    )
    approve(db, service, proposal)
    science.advance_research_tree()
    payload = _PlanAuthor(db).response(
        {
            'upstream': [proposal],
            'mandate_version': science.mandate()['mandate_version'],
            'author_contract_version': 'experiment-plan-design/v4',
            'experimental_materials': {'target_rq_ids': ['rq-1']},
        }
    )
    plan = make_version(service, contract, 'experiment_plan', payload, [proposal['version_id']])
    science.advance_research_tree()
    return plan, sibling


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
    _adopt(service, protocol='stage-rubrics/v7')
    plan, _ = chain(db, service, contract, science)
    routed_plan_review(db, service, plan)
    mandate = science.mandate()
    request = science.request_user_input({'status': 'needs_user_decision',
        'question': 'Adopt the candidate-driven evidence policy?', 'reason': 'Explicit fixture policy authorization.',
        'expected_mandate_version': mandate['mandate_version'], 'idempotency_key': 'candidate-policy-question'})
    science.respond(request['request_id'], expected_mandate_version=mandate['mandate_version'],
        idempotency_key='candidate-policy-answer', answer={'mandate_changes': {
            'evidence_search_policy': 'idea-first-evidence/v3', 'require_supplementary_search': True}})
    proposal = service.get_version(plan['payload']['proposal_version_id'])
    reopen_list = candidates(db.conn, proposal['version_id'])
    view = {
        'upstream_reopen_protocol': UPSTREAM_PROTOCOL,
        'qualified_reopen_protocol': RESEARCH_PROTOCOL,
        'mandate': science.mandate(),
        'research_tree': tree.view(db.conn),
        'research': service.snapshot(),
        'plan_reopen_candidates': reopen_list,
    }
    return plan, proposal, view


def test_real_menu_and_dispatch_checks_allow_verified_upstream_reopen_without_changing_authority(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, proposal, view = rejected_chain(db, service, contract, science)
        assert view['qualified_reopen_protocol'] == RESEARCH_PROTOCOL
        assert view['upstream_reopen_protocol'] == UPSTREAM_PROTOCOL
        before = deepcopy(service.get_version(proposal['version_id']))
        old_qualification = service.eligibility(plan['version_id'])
        budget = RuntimeService(db.conn).budget()
        assert upstream_reopen(view, 'author_artifact', 'proposal', 'reopen', proposal['version_id'])
        source = next(item for item in view['plan_reopen_candidates']
                      if item['target_version'] == proposal['version_id'])
        assert source['affected_fields'] == ['validation']
        assert source['trigger_kind'] == 'review_finding'
        assert service.get_version(proposal['version_id']) == before
        assert service.eligibility(plan['version_id']) == old_qualification
        assert RuntimeService(db.conn).budget() == budget


def test_plan_local_failure_never_becomes_an_upstream_candidate(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        approve(db, service, plan, overrides={'experimental_design': 'partial'})
        routing = repair_routing.current_summary(db.conn, plan)
        assert routing['priority_action'] == 'plan_local'
        assert candidates(db.conn, plan['payload']['proposal_version_id']) == []


def test_routed_upstream_change_is_selected_without_another_policy_call(research):
    with authorized(research) as (db, service, contract, science, _, execution):
        plan, proposal, _ = rejected_chain(db, service, contract, science)
        tree_store.ensure_tree_schema(db.conn)
        eng = TreePipelineEngine(
            db.path.parent,
            db=db,
            mode='fake',
            config={'execution_profile': 'tree_research', 'authorization_scope': 'research_plan'},
        )
        eng.execution_id = execution['execution_id']
        eng.round_id = None
        assessment = {
            'routing_summary': repair_routing.current_summary(db.conn, plan),
            'bundle_id': service.eligibility(plan['version_id'])['review_bundle_id'],
        }
        br_prop = tree_store.insert_branch(
            db.conn, branch_id='br-up-prop', execution_id=execution['execution_id'],
            artifact_id=proposal['artifact_id'], kind='proposal', fork_reason='initial',
        )
        br_plan = tree_store.insert_branch(
            db.conn, branch_id='br-up-plan', execution_id=execution['execution_id'],
            parent_branch_id=br_prop['branch_id'], artifact_id=plan['artifact_id'],
            kind='experiment_plan', fork_reason='initial',
        )
        summary = build_world_state_summary(topic_contract_version=contract['version_id'])
        dep = compute_stage_dependency_digest(contract['version_id'], 'sha-up')
        ckpt_plan = tree_store.insert_checkpoint(
            db.conn, checkpoint_id='ckpt-up-plan', execution_id=execution['execution_id'],
            branch_id=br_plan['branch_id'], stage='stage_5b', stage_status='active',
            version_id=plan['version_id'], evidence_bundle_sha256='sha-up',
            stage_dependency_digest=dep, world_state_summary=summary,
        )
        routed = eng._route_review_blocker(assessment, branch=br_plan, checkpoint=ckpt_plan, version=plan)
        assert routed is not None and routed['action'] == 'fork_upstream'
        assert routed['target_kind'] == 'proposal'
        assert routed['target_version_id'] == proposal['version_id']
        assert routed['trigger']['trigger_kind'] == 'review_finding'
        assert routed['trigger']['affected_fields'] == ['validation']
        assert eng.control_menu_calls == 0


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
        _adopt(service, protocol='stage-rubrics/v7')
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
        routing = repair_routing.current_summary(db.conn, plan, execution_id=execution['execution_id'])
        assert routing['priority_action'] == 'user_scope'
        assert candidates(db.conn, plan['payload']['proposal_version_id']) == []
        tree_store.ensure_tree_schema(db.conn)
        eng = TreePipelineEngine(
            db.path.parent,
            db=db,
            mode='fake',
            config={'execution_profile': 'tree_research', 'authorization_scope': 'research_plan'},
        )
        eng.execution_id = execution['execution_id']
        routed = eng._route_review_blocker(
            {'routing_summary': routing, 'bundle_id': service.eligibility(plan['version_id'])['review_bundle_id']},
            branch={'branch_id': 'b'},
            checkpoint={'checkpoint_id': 'c'},
            version=plan,
        )
        assert routed is not None and routed['action'] == 'user_scope'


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
        tree.check_action(db.conn, {'action': 'review_version', 'target_version': revised['version_id']})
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
        assert not upstream_reopen(view, 'author_artifact', 'proposal', 'reopen', proposal['version_id'])
