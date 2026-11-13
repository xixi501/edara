"""Full delivery retains scientific rejection and the original execution ledger."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import plan_completion as delivery, research_tree as tree
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.user_wait import requests, resume_answered
from tests.framework import test_research_plan_tree as fixtures
from tests.framework.test_research_versions import research, approve
from tests.framework.test_research_dfs import idea, method
from tests.framework.experiment_fixture import make_version
from tests.framework.test_policy_experiments import PlanAuthor


@pytest.fixture
def delivered(research, monkeypatch, request):
    config = deepcopy(fixtures.PLAN_CONFIG)
    config['research_tree']['completion_target'] = delivery.TARGET
    config['author_review_routing'] = 'author-review/v1'
    if getattr(request, 'param', None) == 'reserve_review':
        config.update(final_plan_review_required=True, plan_closeout_policy=delivery.RESERVE_POLICY)
    if getattr(request, 'param', None) == 'review_required':
        config['final_plan_review_required'] = True
    if getattr(request, 'param', None) == 'calibrated':
        config['policy_guidance_version'] = 'goal-context/v6'
    if getattr(request, 'param', None) == 'large_profiles':
        from tests.framework.test_p1a_live_ledger import _profile
        profile = _profile().model_copy(update={'context_window':1_000_000, 'max_output_tokens':393216})
        for key in ('p2_model_config', 'p3_editor_model_config', 'experiment_plan_model_config'):
            config[key] = profile.model_dump(mode='json')
    monkeypatch.setattr(fixtures, 'PLAN_CONFIG', config)
    with fixtures.authorized(research) as values:
        if getattr(request, 'param', None) == 'calibrated':
            from tests.framework.test_stage_rubrics import adopt
            adopt(values[1], protocol='stage-rubrics/v7')
        yield values


def choose_route(db, service, contract):
    value = idea(service, contract, 'bounded-candidate')
    tree.sync(db.conn)
    tree.activate(db.conn, value['version_id'], reason='Choose one current hypothesis', idempotency_key='focus')
    return value


def user_close(db, science, execution):
    question = science.request_user_input({'status':'needs_user_decision', 'question':'Continue repair or deliver the current design?',
        'reason':'An explicit choice is needed', 'options':['continue_repair','deliver_current'],
        'expected_mandate_version':science.mandate()['mandate_version'], 'idempotency_key':'question',
        'job_id':execution['execution_id']})
    answer = science.respond(question['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
        idempotency_key='answer', answer={'resolution':'deliver_current'})
    return delivery.begin(db.conn, trigger='user_request', reason='Deliver with explicitly retained defects',
        basis={'response_id':answer['response_id']}, execution_id=execution['execution_id'])


def finish_chain(db, service, contract, science, parent, *, resources=None):
    child = method(service, contract, parent, 'draft-method')
    tree.sync(db.conn); science.advance_research_tree()
    proposal = make_version(service, contract, 'proposal', {'title':'A prospective comparison',
        'problem':'An effect remains uncertain.', 'gap':'A controlled measurement is missing.',
        'idea':'Compare the declared conditions.', 'method':['Measure each independent unit.'],
        'validation':['Report differences and uncertainty.'], 'rq_coverage':{'rq-1':'direct'}}, [child['version_id']])
    tree.sync(db.conn); science.advance_research_tree()
    payload = PlanAuthor(db).response({'upstream':[proposal], 'mandate_version':science.mandate()['mandate_version'],
        'author_contract_version':'experiment-plan-design/v4', 'experimental_materials':{'target_rq_ids':['rq-1']}})
    payload['limitations'] = ['Upstream assumptions remain unqualified; measurement has not been performed.']
    if resources is not None:
        payload['resource_requirements'] = resources
    plan = make_version(service, contract, 'experiment_plan', payload, [proposal['version_id']])
    tree.sync(db.conn); science.advance_research_tree()
    return plan


def test_single_negative_review_does_not_authorize_draft_parents(delivered):
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    with pytest.raises(FrameworkError, match='Parent has not qualified'):
        method(service, contract, parent, 'too-early')
    with pytest.raises(FrameworkError, match='checked closed strategy'):
        delivery.begin(db.conn, trigger='scientific_stagnation', reason='One score was low',
            basis={'window_id':'missing','no_feasible_route':'assertion'}, execution_id=execution['execution_id'])
    assert delivery.closing(db.conn) is None


def test_qualified_plan_can_finish_delivery_goal_without_entering_closeout(delivered):
    db, service, contract, science, _, execution = delivered
    plan, _ = fixtures.chain(db, service, contract, science)
    approve(db, service, plan)
    science.advance_research_tree()
    assert delivery.closing(db.conn) is None
    view = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
    assert any(o.enabled and o.operation == delivery.TARGET for o in offers_from_view(view))
    result = science.conclude({**fixtures.report(science, plan), 'status':delivery.TARGET})
    assert result['delivery_verified'] and result['design_qualification'] == 'eligible'
    tree.complete(db.conn, result)
    assert tree.view(db.conn)['status'] == delivery.TARGET


def test_complete_unreviewed_plan_is_delivered_without_scientific_acceptance(delivered):
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    rejected = approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    budget = RuntimeService(db.conn).budget()
    receipt = user_close(db, science, execution)
    assert receipt['scientific_acceptance'] is False
    view = snapshot(db.conn, budget_microusd=1_000_000)
    authors = [o for o in offers_from_view(view) if o.enabled and o.action == 'author_artifact']
    assert [o.artifact_kind for o in authors] == ['method']
    plan = finish_chain(db, service, contract, science, parent)
    assert plan['provenance']['plan_completion']['scientific_acceptance'] is False
    assert delivery.completeness(db.conn, plan['version_id'])['complete']
    report = {'status':delivery.TARGET, 'version_id':plan['version_id'],
        'mandate_version':science.mandate()['mandate_version'], 'reason':'Deliver the complete prospective draft.',
        'scope':'Design only, with unresolved upstream limitations.', 'idempotency_key':'deliver'}
    result = science.conclude(report)
    assert result['delivery_verified'] and result['unresolved']
    assert result['design_qualification'] != 'eligible'
    tree.complete(db.conn, result)
    assert tree.view(db.conn)['status'] == delivery.TARGET
    assert service.eligibility(parent['version_id'])['review_bundle_id'] == rejected['review_bundle_id']
    assert RuntimeService(db.conn).budget() == budget
    with pytest.raises(FrameworkError):
        science.conclude({**report, 'status':'plan_reviewed', 'idempotency_key':'false-pass'})


def test_unanswered_request_stays_pending_and_stopped_identity_rejects_answer(delivered):
    db, _, _, science, _, execution = delivered
    runtime = RuntimeService(db.conn)
    question = science.request_user_input({'status':'needs_user_decision', 'question':'Which authorized direction should continue?',
        'reason':'The options have different research scope.', 'options':['first','second'],
        'expected_mandate_version':science.mandate()['mandate_version'], 'idempotency_key':'waiting',
        'job_id':execution['execution_id']})
    runtime.finish(execution['execution_id'], 'waiting', result={'status':'needs_user_decision'})
    assert resume_answered(db.conn, runtime.get_execution(execution['execution_id'])) is None
    assert not requests(db.conn, execution['execution_id'])[0]['answered']
    value = runtime.get_execution(execution['execution_id'])
    runtime.control(value['execution_id'],'stop', expected_control_revision=value['control_revision'], idempotency_key='seal')
    with pytest.raises(FrameworkError, match='sealed'):
        science.respond(question['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
            idempotency_key='late', answer='first')


def test_structurally_saved_but_incomplete_plan_cannot_count_as_delivery(delivered):
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    user_close(db, science, execution)
    plan = finish_chain(db, service, contract, science, parent, resources={})
    assert delivery.completeness(db.conn, plan['version_id']) == {'complete':False,'reason':'missing_plan_section'}
    with pytest.raises(FrameworkError):
        science.conclude({'status':delivery.TARGET, 'version_id':plan['version_id'],
            'mandate_version':science.mandate()['version_id'], 'reason':'Attempt incomplete delivery',
            'scope':'Design only', 'idempotency_key':'incomplete-delivery'})


@pytest.mark.parametrize('delivered', [None, 'calibrated', 'review_required'], indirect=True)
def test_native_loop_finishes_missing_authors_without_new_review_or_policy_calls(delivered):
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    from edara.framework.research.fake import fake_reviewers
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    user_close(db, science, execution)
    before = db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n']
    author = ContrastAuthor(db)
    dispatcher = Dispatcher(db.path.parent, mode='fake', p2_clients={'idea':author,'method':author},
        p3_editor=author, reviewers=fake_reviewers(db), experiment_clients={'experiment_plan':PlanAuthor(db)})
    class NoNewPolicy:
        def select(self, *args, **kwargs):
            raise AssertionError('Recorded closing needs no new route selection')
    loop = PolicyLoop(db.path.parent, NoNewPolicy(), dispatcher, mode='fake', budget_microusd=1_000_000,
        execution_id=execution['execution_id'], config=fixtures.PLAN_CONFIG)
    result = loop.run()
    assert result['status'] == delivery.TARGET, result
    required = bool(execution['config'].get('final_plan_review_required'))
    assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n'] == before + int(required)
    final_id = tree.view(db.conn)['final_version_id']
    assert final_id
    if required:
        qualification = service.eligibility(final_id)
        assert qualification['review_completed']
        assert qualification['qualification'] != 'eligible'
        assert delivery.completeness(db.conn, final_id)['complete']


def test_exact_answer_resumes_once_without_changing_budget(delivered):
    db, _, _, science, _, execution = delivered
    runtime = RuntimeService(db.conn)
    question = science.request_user_input({'status':'needs_user_decision','question':'Which research scope is intended?',
        'reason':'Different scopes require different designs.', 'options':['first','second'],
        'expected_mandate_version':science.mandate()['mandate_version'], 'idempotency_key':'ask-once',
        'job_id':execution['execution_id']})
    runtime.finish(execution['execution_id'], 'waiting', result={'status':'needs_user_decision'})
    before = runtime.budget()
    answer = {'expected_mandate_version':science.mandate()['mandate_version'],'idempotency_key':'answer-once','answer':'first'}
    result = science.respond(question['request_id'], **answer)
    assert science.respond(question['request_id'], **answer) == result
    assert resume_answered(db.conn, runtime.get_execution(execution['execution_id']))
    assert resume_answered(db.conn, runtime.get_execution(execution['execution_id'])) is None
    assert runtime.budget() == before
    with pytest.raises(FrameworkError):
        science.respond(question['request_id'], **{**answer,'idempotency_key':'duplicate','answer':'second'})


def test_budget_exhaustion_does_not_authorize_draft_delivery(delivered):
    from types import SimpleNamespace
    db, service, contract, _, _, execution = delivered
    choose_route(db, service, contract)
    before = RuntimeService(db.conn).budget()
    with pytest.raises(FrameworkError, match='Unknown closing trigger'):
        delivery.begin(db.conn, trigger='budget_protection', reason='No stage budget is allocated',
            basis={}, execution_id=execution['execution_id'])
    assert not delivery.maybe_close(SimpleNamespace(db=db), {'status':'paused_budget'})
    assert delivery.closing(db.conn) is None
    assert RuntimeService(db.conn).budget() == before


def test_external_limit_routing_requires_author_confirmation_then_delivers(delivered):
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.models import ExecutionContext, ReviewRequest
    from edara.framework.research.reviews import Reviewer, run_bundle

    class ExternalLimitReviewer(FakeStageClient):
        def response(self, request):
            result = super().response(request)
            packet = request['packet']
            result['items']['experimental_design'] = {
                'verdict': 'partial',
                'reason': 'The exact public checkpoint identity is unavailable.',
                'evidence_ids': [],
                'required_changes': ['Bind the exact public checkpoint or retain the external limit.'],
            }
            result['repair_routing'] = {
                'protocol': 'plan-repair-routing/v1',
                'blockers': [{
                    'criterion': 'experimental_design',
                    'action': 'external_limit',
                    'responsible_version': packet['target']['version_id'],
                    'affected_fields': ['resource_requirements'],
                    'conflict_refs': ['packet:/target/payload/resource_requirements'],
                    'reason': 'Only an unavailable external public checkpoint remains.',
                }],
            }
            return result

    class ConfirmationAuthor(FakeStageClient):
        def response(self, packet):
            assert packet['external_limit_confirmation']['protocol'] == 'external-limit-confirmation/v1'
            return {
                'base_version_id': packet['base_version_id'],
                'needs_policy': 'evidence_needed',
                'reason': 'The exact external resource is still unavailable; no Plan-local repair remains.',
            }

    class NoNewPolicy:
        def select(self, *args, **kwargs):
            raise AssertionError('Routed external delivery must not buy another Policy selection')

    db, service, contract, science, _, execution = delivered
    plan, _ = fixtures.chain(db, service, contract, science)
    reviewer = Reviewer(
        'external-limit-reviewer',
        'fixture',
        'external-limit-reviewer-config',
        ExternalLimitReviewer(db),
    )
    policy = service.review_policy(plan['version_id'], reviewers=[reviewer.descriptor()])
    bundle = service.prepare_review(ReviewRequest(
        version_id=plan['version_id'],
        expected_head=plan['version_id'],
        expected_topic_contract_version=plan['topic_contract_version'],
        idempotency_key='review-external-limit',
        mode='fake',
        execution_context=ExecutionContext(source='test', actor='operator'),
    ), policy)
    run_bundle(db, bundle['bundle_id'], [reviewer])
    science.advance_research_tree()
    view = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
    assert view['plan_repair_routing']['external_only']
    assert delivery.closing(db.conn) is None
    dispatcher = Dispatcher(
        db.path.parent,
        mode='fake',
        experiment_clients={'experiment_plan': ConfirmationAuthor(db)},
    )
    loop = PolicyLoop(
        db.path.parent,
        NoNewPolicy(),
        dispatcher,
        mode='fake',
        budget_microusd=1_000_000,
        execution_id=execution['execution_id'],
        config=fixtures.PLAN_CONFIG,
    )
    result = loop.run()
    assert result['status'] == delivery.TARGET, result
    outcome = json.loads(db.fetchone(
        "SELECT data_json FROM policy_science_conclusions ORDER BY rowid DESC LIMIT 1"
    )['data_json'])
    assert outcome['delivery_verified']
    assert outcome['delivery']['scientific_qualification'] != 'eligible'
    assert delivery.closing(db.conn)['scientific_acceptance'] is False
    assert outcome['execution_authorized'] is False
    assert outcome['design_qualification'] != 'eligible'


def test_mixed_local_and_external_routes_cannot_start_limited_delivery(delivered, monkeypatch):
    db, service, contract, science, _, execution = delivered
    fixtures.chain(db, service, contract, science)
    monkeypatch.setattr(
        "edara.framework.research.repair_routing.current_summary",
        lambda *args, **kwargs: {
            "external_only": False,
            "priority_action": "plan_local",
            "blockers": [{"action": "plan_local"}],
        },
    )
    with pytest.raises(FrameworkError, match="external_limit"):
        delivery.external_limits_basis(db.conn, execution['execution_id'])


def test_checked_scientific_stagnation_can_deliver_with_all_negative_reviews_retained(delivered):
    from tests.framework.test_policy_science import _decision, _job
    from edara.framework.research.models import VersionRequest
    db, service, contract, science, mandate, execution = delivered
    current = choose_route(db, service, contract)
    science.sync_families()
    family = science.family_for(current['version_id'])
    problem = science.register_problem(family, {'criterion':'rq:rq-1','stage':'idea','required_action':'resolve'})
    for index in range(5):
        approve(db, service, current, overrides={'rq:rq-1':'partial'})
        decision = _decision(mandate, current, science, action='review_version', problems=[problem])
        job = _job(db, 'checked-'+str(index), result={'status':'done'})
        admission = science.admit(decision, job)
        science.record_outcome(job, decision, {'status':'done','version_id':current['version_id']})
        if index < 4:
            current = service.create_version(VersionRequest(artifact_id=current['artifact_id'], kind='idea',
                expected_head=current['version_id'], topic_contract_version=contract['version_id'],
                idempotency_key='refine-'+str(index), reason='Refine the proposed contrast',
                execution_context={'source':'test','actor':'author'},
                payload={**current['payload'],'prediction':'A distinct unverified prediction '+str(index)}))
            tree.sync(db.conn); science.sync_families()
    assert science._window_progress(admission['strategy_window_id'])['closed']
    delivery.begin(db.conn, trigger='scientific_stagnation', reason='This checked route made no substantive progress',
        basis={'window_id':admission['strategy_window_id'],'no_feasible_route':['Further restatement adds no testable distinction']},
        execution_id=execution['execution_id'])
    plan = finish_chain(db, service, contract, science, current)
    assert delivery.completeness(db.conn, plan['version_id'])['complete']
    assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n'] == 5
    assert service.eligibility(plan['version_id'])['qualification'] != 'eligible'


@pytest.mark.parametrize('delivered', [None, 'large_profiles'], indirect=True)
def test_exhausted_engineering_uses_original_isolation_before_closing(delivered):
    from types import SimpleNamespace
    from edara.framework.execution.context import job_scope
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.failure_recovery import capture
    from tests.framework.test_author_review_routing import saved_author
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    saved_author(db, parent)
    observation = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
    job = start_job(db, kind='policy_review_version', phase='policy', payload={})
    decision = {'action':'review_version','target_version':parent['version_id']}
    with job_scope(db, job):
        failure = capture(db.conn, decision, observation, RuntimeError('Recorded local adapter failure'), job_id=job)
        finish_job(db, job, status='failed', error='Original adapter failure')
    assert failure['next_action'] == 'isolate_and_replan'
    before = RuntimeService(db.conn).budget()
    with pytest.raises(FrameworkError, match='Continue executable repair'):
        delivery.begin(db.conn, trigger='engineering_exhausted', reason='A single task failed',
            basis={'failure_ids':[failure['failure_id']], 'no_executable_repair':True}, execution_id=execution['execution_id'])
    # The independent source path is actually attempted and records its own
    # terminal engineering failure before closing is authorized.
    fresh = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
    for offer in offers_from_view(fresh):
        if offer.enabled and offer.action == 'admit_evidence':
            other = start_job(db, kind='policy_admit_evidence', phase='policy', payload={'source':offer.parameters})
            with job_scope(db, other):
                capture(db.conn, {'action':offer.action,'parameters':offer.parameters}, fresh,
                    RuntimeError('Recorded independent adapter failure'), job_id=other)
                finish_job(db, other, status='failed', error='Recorded independent adapter failure')
    loop = SimpleNamespace(db=db, config=fixtures.PLAN_CONFIG, execution_id=execution['execution_id'],
        _research_snapshot=lambda: snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000))
    result = {'status':'waiting_engineering', 'error':'No executable repair remains'}
    assert delivery.maybe_close(loop, result), result
    receipt = delivery.closing(db.conn)
    assert receipt['trigger'] == 'engineering_exhausted'
    plan = finish_chain(db, service, contract, science, parent)
    assert delivery.completeness(db.conn, plan['version_id'])['complete']
    assert RuntimeService(db.conn).budget() == before
    assert db.fetchone('SELECT error FROM jobs WHERE job_id=?', (job,))['error'] == 'Original adapter failure'


def test_admitted_reference_validation_survives_display_pagination(delivered):
    from edara.framework.policy.offers import OfferSelection, offer_to_decision
    from edara.framework.policy.validator import validate_research
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    user_close(db, science, execution)
    science.sync_families()
    view = snapshot(db.conn, budget_microusd=1_000_000)
    offer = next(o for o in offers_from_view(view) if o.enabled and o.action == 'author_artifact')
    aliases = [k for k, v in offer.catalog.items() if v['kind'] == 'evidence']
    assert aliases
    selected = OfferSelection(offer_id=offer.offer_id, reason='Complete the draft.',
        research_task={'problem_refs':[k for k,v in offer.catalog.items() if v['kind']=='problem'], 'evidence_refs':aliases, 'change':'Complete the missing method on the exact authorized route.',
                       'approach':'Integrate the bound drafts and saved criticisms, disclose unresolved defects and uncertainty, and invent no evidence or results.', 'expected_information':'A complete prospective design section with explicit remaining defects.'})
    from jsonschema import Draft202012Validator
    assert not list(Draft202012Validator(offer.task_schema).iter_errors(selected.research_task)), offer.task_schema
    decision = offer_to_decision(offer, selected)
    view['evidence'] = []  # Presentation pagination cannot revoke stored evidence hashes.
    view['atom_evidence_needs'] = [{'history_format':'atom-evidence-history/v2', 'history':[
        {'result':{'cards':[{'evidence_id':identity} for identity in decision.evidence_refs]}}]}]
    assert not validate_research(decision, view, remaining_microusd=1_000_000)
    for binding in (None, 'unavailable:evidence_missing'):
        bad = deepcopy(view)
        if binding is None:
            bad['evidence_bindings'].pop(decision.evidence_refs[0])
        else:
            bad['evidence_bindings'][decision.evidence_refs[0]] = binding
        assert 'scientific authoring and assessment require exact admitted body evidence' in validate_research(
            decision, bad, remaining_microusd=1_000_000)


def test_human_delivery_retires_only_quiescent_exact_route_review(delivered):
    from edara.framework.policy.entrypoints import start_job, finish_job
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    job = start_job(db, kind='policy_review_version', phase='policy_dispatch',
        payload={'decision':{'action':'review_version','target_version':parent['version_id']}})
    from edara.framework.execution.context import job_scope
    from edara.framework.research.models import ReviewRequest, ExecutionContext
    from edara.framework.research.fake import fake_reviewers
    with job_scope(db, job, reference_existing=True):
        policy = service.review_policy(parent['version_id'], reviewers=[r.descriptor() for r in fake_reviewers(db)])
        bundle = service.prepare_review(ReviewRequest(version_id=parent['version_id'], expected_head=parent['version_id'],
            expected_topic_contract_version=contract['version_id'], idempotency_key='unfinished-review', mode='fake',
            execution_context=ExecutionContext(source='test', actor='operator')), policy)
        finish_job(db, bundle['job_id'], status='blocked', error='execution_paused')
    finish_job(db, job, status='blocked', error='execution_paused')
    before = RuntimeService(db.conn).budget()
    receipt = user_close(db, science, execution)
    assert receipt['deferred_reviews'][0]['root_job_id'] == job
    assert receipt['deferred_reviews'][0]['bundle_ids'] == [bundle['bundle_id']]
    assert RuntimeService(db.conn).supersession(job)
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(job,))['status'] == 'failed'
    assert RuntimeService(db.conn).budget() == before
    science.sync_families()
    view = snapshot(db.conn, budget_microusd=1_000_000)
    view['output_pending'] = [{'status':'blocked','action_job_id':job,
        'decision':{'action':'review_version','target_version':parent['version_id'],
                    'contract_version':contract['version_id']}}]
    from edara.framework.policy.offers import OfferSelection, offer_to_decision
    from edara.framework.policy.validator import validate_research
    offer = next(o for o in offers_from_view(view) if o.enabled and o.action == 'author_artifact')
    selected = OfferSelection(offer_id=offer.offer_id, reason='Complete the authorized draft.', research_task={
        'problem_refs':[k for k,v in offer.catalog.items() if v['kind']=='problem'],
        'evidence_refs':[k for k,v in offer.catalog.items() if v['kind']=='evidence'],
        'change':'Complete the missing method with unresolved Review disclosed.',
        'approach':'Integrate bound evidence and prior criticisms without inventing results.',
        'expected_information':'A complete prospective method.'})
    decision = offer_to_decision(offer, selected)
    pending = {'bundle_id':bundle['bundle_id'], 'version_id':parent['version_id'], 'status':'unavailable'}
    view['technical_pending'] = [pending, dict(pending)]
    assert not validate_research(decision, view, remaining_microusd=1_000_000)
    for changed in ({'bundle_id':'different-review'}, {'bundle_id':None}, {'version_id':'other-version'}):
        assert not delivery.deferred_review_pending(view, {**pending, **changed})
    view['technical_pending'] = [{**pending, 'bundle_id':'different-review'}]
    assert 'resolve the original technical operation before revising its dependent science' in validate_research(
        decision, view, remaining_microusd=1_000_000)
    plan = finish_chain(db, service, contract, science, parent)
    assert delivery.completeness(db.conn, plan['version_id'])['complete']
    assert service.eligibility(plan['version_id'])['qualification'] != 'eligible'


def test_delivery_cannot_ignore_active_review_or_unresolved_transport(delivered, monkeypatch):
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.execution import retained_liabilities
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    job = start_job(db, kind='policy_review_version', phase='policy_dispatch',
        payload={'decision':{'action':'review_version','target_version':parent['version_id']}})
    finish_job(db, job, status='blocked', error='execution_paused')
    from edara.framework.execution.context import job_scope
    with job_scope(db, job, reference_existing=True):
        child = start_job(db, kind='research_review', phase='research_review', payload={})
    with pytest.raises(FrameworkError, match='Drain Review'):
        user_close(db, science, execution)
    finish_job(db, child, status='blocked', error='execution_paused')
    monkeypatch.setattr(retained_liabilities, 'unresolved', lambda *a, **k: [{'operation_id':'unknown-original'}])
    with pytest.raises(FrameworkError, match='Reconcile original requests'):
        user_close(db, science, execution)
    assert delivery.closing(db.conn) is None


def test_closing_rebuilds_proposal_after_method_changes_and_recovers_unsent_plan(research, monkeypatch):
    import json
    from unittest.mock import patch
    from edara.framework.research.models import VersionRequest
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.technical_recovery import preview, apply
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    from tests.framework.test_p1a_live_ledger import _profile
    from edara.framework.providers.live import prepare_call
    from langchain_core.messages import HumanMessage, SystemMessage
    config=deepcopy(fixtures.PLAN_CONFIG)
    config['research_tree']['completion_target']='plan_delivered'
    config['author_review_routing']='author-review/v1'
    monkeypatch.setattr(fixtures,'PLAN_CONFIG',config)
    with fixtures.authorized(research) as (db,service,contract,science,_,execution):
        parent = choose_route(db, service, contract)
        approve(db, service, parent)
        user_close(db, science, execution)
        original_method = method(service, contract, parent, 'closing-method')
        tree.sync(db.conn); science.advance_research_tree()
        proposal = make_version(service, contract, 'proposal', {'title':'An unresolved prospective comparison',
            'problem':'An effect remains uncertain.', 'gap':'A controlled measurement is missing.',
            'idea':'Compare the declared conditions.', 'method':['Measure each independent unit.'],
            'validation':['Report differences and uncertainty.'], 'rq_coverage':{'rq-1':'direct'}}, [original_method['version_id']])
        tree.sync(db.conn); science.advance_research_tree()
        revised = service.create_version(VersionRequest(artifact_id=original_method['artifact_id'],kind='method',
            expected_head=original_method['version_id'],topic_contract_version=contract['version_id'],
            dependency_version_ids=[parent['version_id']],
            idempotency_key='revised-upstream',reason='Revise the actual upstream method.',
            execution_context={'source':'test','actor':'author'},
            payload={**original_method['payload'],'steps':['Change the prospective sampling definition.']}))
        tree.sync(db.conn)
        assert set(delivery.current_chain(db.conn)) == {'idea','method'}
        assert delivery.current_chain(db.conn)['method']['version_id']==revised['version_id']
        rt=RuntimeService(db.conn);now=rt.get_execution(execution['execution_id'])
        rt.control(execution['execution_id'],'pause',expected_control_revision=now['control_revision'],idempotency_key='fixture-pause')
    now=rt.get_execution(execution['execution_id'])
    rt.control(execution['execution_id'],'resume',expected_control_revision=now['control_revision'],idempotency_key='fixture-resume')
    author=ContrastAuthor(db)
    class PreparedPlan(PlanAuthor):
        def complete_json(self,system,user,*,job_id,kind,**kwargs):
            profile=_profile();prepared=prepare_call(profile,[SystemMessage(content=system),HumanMessage(content=user)],[],output_limit=4096)
            ops=OperationService(db.conn);ops.initialize()
            ops.prepare('old-unsent-plan',job_id=job_id,kind=kind,profile=profile,prepared=prepared,
                request={'system':system,'user':user,'prepared':prepared.model_dump(mode='json')})
            ops.claim('old-unsent-plan')
            pytest.fail('A stale Proposal must never be sent')
    class NoPolicy:
        def select(self,*args,**kwargs):
            pytest.fail('Recorded closing requires no new scientific route choice')
    def dispatcher(plan):
        return Dispatcher(db.path.parent,mode='fake',p2_clients={'idea':author,'method':author},p3_editor=author,
            reviewers=fake_reviewers(db),experiment_clients={'experiment_plan':plan})
    loop=PolicyLoop(db.path.parent,NoPolicy(),dispatcher(PreparedPlan(db)),mode='fake',
        budget_microusd=1_000_000,execution_id=execution['execution_id'],config=fixtures.PLAN_CONFIG)
    # Reproduce the former kind-only chain projection on isolated fixture state.
    with patch.object(delivery,'compatible_chain',side_effect=lambda versions:{v['kind']:v for v in versions}), \
         patch.object(delivery,'current_chain',return_value={'idea':parent,'method':revised,'proposal':proposal}):
        result=loop.run()
    assert result['status']=='paused',result
    original=OperationService(db.conn).get('old-unsent-plan')
    assert original['attempts']==[]
    proposed=preview(db.conn,execution['execution_id'])
    assert proposed['applicable'] and proposed['recovery_kind']=='unclaimed_closing_chain',proposed
    money=RuntimeService(db.conn).budget()
    receipt=apply(db.conn,execution['execution_id'],expected_preview_id=proposed['preview_id'],
        expected_control_revision=proposed['control_revision'],idempotency_key='replan-unsent-closing',
        reason='Rebuild the earliest incompatible closing stage after source repair')
    assert RuntimeService(db.conn).budget()==money
    RuntimeService(db.conn).control(execution['execution_id'],'resume',expected_control_revision=receipt['control_revision'],idempotency_key='resume-closing')
    result=PolicyLoop(db.path.parent,NoPolicy(),dispatcher(PlanAuthor(db)),mode='fake',budget_microusd=1_000_000,
        execution_id=execution['execution_id'],run_id=loop.run_id,resume=True,config=fixtures.PLAN_CONFIG).run()
    assert result['status']=='plan_delivered',result
    chain=delivery.current_chain(db.conn)
    assert chain['method']['version_id']==revised['version_id']
    assert chain['proposal']['version_id']!=proposal['version_id']
    assert OperationService(db.conn).get('old-unsent-plan')['attempts']==[]
    assert OperationService(db.conn).get('old-unsent-plan')['request']==original['request']


def test_batch_terminal_projection_reuses_reads_without_changing_proof(delivered, tmp_path, monkeypatch):
    from contextlib import contextmanager, nullcontext
    from edara.framework.execution import batch as batch_module
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    user_close(db, science, execution)
    plan = finish_chain(db, service, contract, science, parent)
    result = science.conclude({'status':delivery.TARGET, 'version_id':plan['version_id'],
        'mandate_version':science.mandate()['mandate_version'], 'reason':'Complete prospective draft.',
        'scope':'Design only with unresolved defects.', 'idempotency_key':'deliver'}, job_id=execution['execution_id'])
    tree.complete(db.conn, result)
    RuntimeService(db.conn).finish(execution['execution_id'], 'completed', result={'status':delivery.TARGET})
    entry = {'entry_id':'one','workspace':str(db.path.parent),'execution_id':execution['execution_id'],
             'policy_run_id':'fixture','status':'completed','desired_control':'run'}
    manifest = {'entries':[{**entry,'allocation_microusd':1_000_000,'config':{
        'authorization_scope':'research_plan','research_tree':{'completion_target':delivery.TARGET}}}]}
    batch = batch_module.BatchService(tmp_path/'registry.db')
    connect = batch_module._connect
    queries = []
    @contextmanager
    def traced(path, *, write=False):
        assert not write
        with connect(path, write=False) as conn:
            conn.set_trace_callback(lambda sql: queries.append(sql) if sql.lstrip().upper().startswith('SELECT') else None)
            yield conn
    monkeypatch.setattr(batch_module, '_connect', traced)
    before = RuntimeService(db.conn).budget()
    cached = batch._topic(manifest, entry)
    cached_reads = len(queries); queries.clear()
    with monkeypatch.context() as comparison:
        comparison.setattr(batch_module, 'read_scope', lambda conn: nullcontext())
        original = batch._topic(manifest, entry)
    assert cached == original
    assert cached['delivery_verified'] and cached['goal_verified']
    assert not cached['plan_reviewed_verified']
    assert cached_reads < len(queries)
    assert RuntimeService(db.conn).budget() == before


@pytest.mark.parametrize('delivered', ['review_required'], indirect=True)
def test_final_review_requirement_cannot_be_disabled_on_recovery(delivered):
    db, service, contract, science, _, execution = delivered
    config = {**fixtures.PLAN_CONFIG, 'final_plan_review_required':False}
    recovery = RuntimeService(db.conn).submit({'kind':'policy'}, idempotency_key='downgraded-recovery',
        config=config, budget_microusd=1_000_000)
    with pytest.raises(FrameworkError) as denied:
        tree.configure(db.conn, config, recovery['execution_id'])
    assert denied.value.code == 'research_tree_authorization_conflict'
    assert tree.configuration(db.conn)['final_plan_review_required']


@pytest.mark.parametrize('delivered', [None, 'reserve_review'], indirect=True)
def test_budget_reserve_closeout_requires_explicit_frozen_authority(delivered, monkeypatch):
    db, service, contract, science, _, execution = delivered
    choose_route(db, service, contract)
    before = RuntimeService(db.conn).budget()
    with pytest.raises(FrameworkError) as denied:
        delivery.reserve_basis(db.conn, execution['execution_id'])
    assert denied.value.code == ('plan_closeout_reserve_not_reached'
        if execution['config'].get('plan_closeout_policy') else 'plan_closeout_authorization_invalid')
    monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve', lambda budget: budget['limit_microusd'])
    if execution['config'].get('plan_closeout_policy'):
        basis = delivery.reserve_basis(db.conn, execution['execution_id'])
        assert basis['budget_granted'] is False
        with pytest.raises(FrameworkError, match='balance changed'):
            delivery.begin(db.conn, trigger='budget_reserve', reason='Reject altered budget proof',
                basis={**basis, 'available_microusd':0}, execution_id=execution['execution_id'])
    else:
        with pytest.raises(FrameworkError):
            delivery.reserve_basis(db.conn, execution['execution_id'])
    assert RuntimeService(db.conn).budget() == before


@pytest.mark.parametrize('delivered', ['reserve_review'], indirect=True)
@pytest.mark.parametrize('source_gap', [False, True])
def test_budget_reserve_finishes_reviewed_limited_chain(delivered, monkeypatch, source_gap):
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.policy import search_obligations
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    rejected = approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    before = RuntimeService(db.conn).budget()
    # Scale the existing reserve down to this offline fixture's 1M cap.
    monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve', lambda budget: budget['limit_microusd'])
    original = search_obligations.projection
    if source_gap:
        def projection(conn, *args, **kwargs):
            value = original(conn, *args, **kwargs)
            version = service.get_version(kwargs.get('version_id')) if kwargs.get('version_id') else None
            if version and version['kind'] == 'experiment_plan':
                return {**value, 'blocking_reasons':['atom_search_required']}
            return value
        monkeypatch.setattr(search_obligations, 'projection', projection)
    author = ContrastAuthor(db)
    dispatcher = Dispatcher(db.path.parent, mode='fake', p2_clients={'idea':author,'method':author},
        p3_editor=author, reviewers=fake_reviewers(db), experiment_clients={'experiment_plan':PlanAuthor(db)})
    class NoNewPolicy:
        def select(self, *args, **kwargs):
            raise AssertionError('Explicit reserve closeout uses the existing deterministic native tasks')
    result = PolicyLoop(db.path.parent, NoNewPolicy(), dispatcher, mode='fake', budget_microusd=1_000_000,
        execution_id=execution['execution_id'], config=fixtures.PLAN_CONFIG).run()
    assert result['status'] == delivery.TARGET, result
    final_id = tree.view(db.conn)['final_version_id']
    assessment = service.eligibility(final_id)
    assert assessment['review_completed'] and assessment['review_bundle_id']
    assert assessment['qualification'] != 'eligible'
    assert delivery.completeness(db.conn, final_id)['complete']
    if source_gap:
        assert {'code':'atom_search_required'} in assessment['blocking_reasons']
    assert service.eligibility(parent['version_id'])['review_bundle_id'] == rejected['review_bundle_id']
    assert delivery.closing(db.conn)['trigger'] == 'budget_reserve'
    assert RuntimeService(db.conn).budget() == before


@pytest.mark.parametrize('changes', [
    {'plan_closeout_policy':'unknown'},
    {'plan_closeout_policy':'budget-reserve/v1'},
    {'plan_closeout_policy':'budget-reserve/v1', 'final_plan_review_required':False},
])
def test_reserve_closeout_configuration_cannot_skip_independent_review(changes):
    from edara.framework.policy.runtime import freeze_runtime_config
    with pytest.raises(FrameworkError):
        freeze_runtime_config(changes)


@pytest.mark.parametrize('delivered', ['reserve_review'], indirect=True)
@pytest.mark.parametrize('unknown', [False, True])
def test_budget_reserve_never_releases_unknown_or_inflight_hold(delivered, monkeypatch, unknown):
    from tests.framework.test_execution_operations import _prepare
    db, service, contract, science, _, execution = delivered
    choose_route(db, service, contract)
    monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve', lambda budget: budget['limit_microusd'])
    operations, prepared = _prepare(db, 'reserve-inflight', 'reserve-inflight-job')
    operations.claim('reserve-inflight')
    if unknown:
        operations.record_failure('reserve-inflight', 1, FrameworkError('outcome_unknown', 'No certified closure proof'))
    before = RuntimeService(db.conn).budget()
    with pytest.raises(FrameworkError) as blocked:
        delivery.reserve_basis(db.conn, execution['execution_id'])
    assert blocked.value.code == 'research_tree_waiting'
    assert RuntimeService(db.conn).budget() == before
    assert before['outstanding_hold_microusd'] > 0
    assert not delivery.closing(db.conn)


@pytest.mark.parametrize('delivered', ['reserve_review'], indirect=True)
@pytest.mark.parametrize('lower_scope', ['topic', 'run'])
def test_budget_reserve_uses_lower_topic_and_run_balance(delivered, monkeypatch, lower_scope):
    db, service, contract, science, _, execution = delivered
    original = RuntimeService.budget
    monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve', lambda budget: budget['limit_microusd'])
    def limited(runtime, scope_id='topic'):
        value = original(runtime, scope_id)
        if scope_id == ('topic' if lower_scope == 'topic' else 'run:'+execution['execution_id']):
            return {**value, 'available_microusd':value['available_microusd']-100}
        return value
    monkeypatch.setattr(RuntimeService, 'budget', limited)
    basis = delivery.reserve_basis(db.conn, execution['execution_id'])
    assert basis['available_microusd'] == original(RuntimeService(db.conn))['available_microusd']-100
    assert set(basis['budget_revision']) == {'topic','run'}


@pytest.mark.parametrize('delivered', ['review_required'], indirect=True)
@pytest.mark.parametrize('completed', [False,True])
def test_completed_child_review_resolves_wrapper_without_rewriting_failure(delivered, completed):
    from edara.framework.execution.context import job_scope
    from edara.framework.policy.entrypoints import start_job,finish_job
    db,service,contract,science,_,execution=delivered
    parent=choose_route(db,service,contract)
    approve(db,service,parent,overrides={'rq:rq-1':'partial'})
    user_close(db,science,execution)
    plan=finish_chain(db,service,contract,science,parent)
    wrapper=start_job(db,kind='policy_review_version',phase='policy_actions',
        payload={'decision':{'target_version':plan['version_id']}})
    if completed:
        with job_scope(db,wrapper):
            approve(db,service,plan,overrides={'rq:rq-1':'partial'},key='captured-final-review')
    finish_job(db,wrapper,status='blocked',error='Original failed native Review wrapper')
    before=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(wrapper,)))
    changes=db.conn.total_changes
    if completed:
        tree._no_pending(db.conn)
    else:
        with pytest.raises(FrameworkError) as blocked:
            tree._no_pending(db.conn)
        assert blocked.value.code=='research_tree_waiting'
    assert db.conn.total_changes==changes
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(wrapper,)))==before
