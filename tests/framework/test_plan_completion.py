"""Full delivery retains scientific rejection and the original execution ledger."""
from copy import deepcopy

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
    if getattr(request, 'param', None) == 'calibrated':
        config['policy_guidance_version'] = 'goal-context/v6'
    if getattr(request, 'param', None) in {'costly','boundary'}:
        from tests.framework.test_p1a_live_ledger import _profile
        profile = _profile().model_dump(mode='json')
        profile['pricing']['input_microusd_per_million'] = 10_000_000 if request.param == 'costly' else 790_000
        for key in ('p2_model_config','p3_editor_model_config','experiment_plan_model_config'):
            config[key] = profile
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


@pytest.mark.parametrize('delivered', [None, 'calibrated'], indirect=True)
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
    assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n'] == before
    assert tree.view(db.conn)['final_version_id']


@pytest.mark.parametrize('delivered', ['costly'], indirect=True)
def test_closing_quote_protects_original_budget_before_optional_send(delivered):
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.context import job_scope
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import _prepared
    db, service, contract, science, _, execution = delivered
    choose_route(db, service, contract)
    config = RuntimeService(db.conn).get_execution(execution['execution_id'])['config']
    quote = delivery.reserve(db.conn, config)
    assert [s['kind'] for s in quote['steps']] == ['method','proposal','experiment_plan']
    assert all(s['correction_attempts'] == 2 for s in quote['steps'])
    before = RuntimeService(db.conn).budget()
    job = start_job(db, kind='optional-scientific-improvement', phase='policy', payload={})
    with job_scope(db, job):
        from edara.framework.domain.live import ModelProfile
        from edara.framework.providers.live import prepare_call
        from langchain_core.messages import HumanMessage, SystemMessage
        profile = ModelProfile.model_validate(config['p2_model_config'])
        prepared = prepare_call(profile, [SystemMessage(content='system'), HumanMessage(content='user')], [], output_limit=4096)
        operations = OperationService(db.conn); operations.initialize()
        operations.prepare('optional-call', job_id=job, kind='fixture', profile=profile, prepared=prepared,
            request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
        with pytest.raises(FrameworkError) as blocked:
            operations.claim('optional-call', job_id=job)
    assert blocked.value.code == 'plan_completion_budget_protected'
    assert not operations.get('optional-call')['attempts']
    assert RuntimeService(db.conn).budget() == before
    assert quote['cost_bound_microusd'] > before['available_microusd']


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


@pytest.mark.parametrize('delivered', ['boundary'], indirect=True)
def test_budget_block_closes_through_original_authors_without_sending_optional_request(delivered):
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.context import job_scope
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.failure_recovery import capture, history
    from edara.framework.domain.live import ModelProfile
    from edara.framework.providers.live import prepare_call
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_policy_offer_integration import ContrastAuthor
    db, service, contract, science, _, execution = delivered
    parent = choose_route(db, service, contract)
    approve(db, service, parent, overrides={'rq:rq-1':'partial'})
    profile = ModelProfile.model_validate(execution['config']['p2_model_config'])
    prepared = prepare_call(profile, [SystemMessage(content='system'), HumanMessage(content='user')], [], output_limit=4096)
    observation = snapshot(db.conn, execution_id=execution['execution_id'], budget_microusd=1_000_000)
    job = start_job(db, kind='optional-improvement', phase='policy', payload={})
    operations = OperationService(db.conn); operations.initialize()
    with job_scope(db, job):
        operations.prepare('unsent-optional', job_id=job, kind='fixture', profile=profile, prepared=prepared,
            request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
        with pytest.raises(FrameworkError) as guarded:
            operations.claim('unsent-optional', job_id=job)
        assert guarded.value.code == 'plan_completion_budget_protected'
        capture(db.conn, {'action':'policy_selection'}, observation, guarded.value, job_id=job)
        finish_job(db, job, status='failed', error=guarded.value)
    author = ContrastAuthor(db)
    dispatcher = Dispatcher(db.path.parent, mode='fake', p2_clients={'method':author}, p3_editor=author,
        experiment_clients={'experiment_plan':PlanAuthor(db)})
    loop = PolicyLoop(db.path.parent, object(), dispatcher, mode='fake', budget_microusd=1_000_000,
        execution_id=execution['execution_id'], config=fixtures.PLAN_CONFIG)
    result = {'status':'waiting_engineering'}
    assert delivery.maybe_close(loop, result), result
    assert delivery.closing(db.conn)['trigger'] == 'budget_protection'
    assert loop.run()['status'] == delivery.TARGET
    assert len(history(db.conn)) == 1
    assert not operations.get('unsent-optional')['attempts']
    assert RuntimeService(db.conn).budget()['limit_microusd'] == 1_000_000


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


def test_exhausted_engineering_uses_original_isolation_before_closing(delivered):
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
    receipt = delivery.begin(db.conn, trigger='engineering_exhausted', reason='No executable repair remains',
        basis={'failure_ids':[failure['failure_id']], 'no_executable_repair':True}, execution_id=execution['execution_id'])
    assert receipt['trigger'] == 'engineering_exhausted'
    plan = finish_chain(db, service, contract, science, parent)
    assert delivery.completeness(db.conn, plan['version_id'])['complete']
    assert RuntimeService(db.conn).budget() == before
    assert db.fetchone('SELECT error FROM jobs WHERE job_id=?', (job,))['error'] == 'Original adapter failure'
