"""Bounded Plan DFS uses original R1/R2 gates and never grants preparation."""
from copy import deepcopy
from contextlib import contextmanager
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_tree as tree
from edara.framework.policy.author_review import pending
from edara.framework.policy.offers import offers_from_view, offer_to_decision
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.science_models import EXPERIMENT_ACTIONS
from edara.framework.research.policy import LIGHT_POLICY, PLAN_POLICY, active_policy
from tests.framework.experiment_fixture import make_version
from tests.framework.test_author_review_routing import saved_author
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_research_dfs import CONFIG as PREP_CONFIG, idea, method
from tests.framework.test_research_versions import research, approve

PLAN_CONFIG = {'mode': 'fake', 'policy_protocol': 'research/offers-v2',
    'authorization_scope': 'research_plan',
    'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'}}


@pytest.mark.parametrize('case', ['isolated', 'no_receipt', 'orphaned_child', 'integrity_child', 'authorization_child',
    'active_attempt', 'unknown_attempt', 'other_round', 'task_contract', 'state_changed', 'science', 'source_unavailable', 'authorization'])
def test_route_change_respects_task_isolation_without_discarding_uncertain_work(research, case):
    from edara.framework.execution.context import job_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.failure_recovery import capture, isolated_branch, resolved
    from edara.framework.policy.research_rounds import historical_scope
    from tests.framework.test_execution_operations import _prepared
    with authorized(research) as (db, service, contract, science, _, execution):
        candidate = idea(service, contract, 'independent-route')
        tree.sync(db.conn)
        parent = start_job(db, kind='fixture_isolated_work', phase='fixture', payload={})
        view = {'topic_core': {'round_id': None}}
        with job_scope(db, parent):
            child = start_job(db, kind='fixture_child', phase='fixture', payload={})
            if case in {'active_attempt', 'unknown_attempt'}:
                profile, prepared = _prepared()
                with job_scope(db, child):
                    ops = OperationService(db.conn)
                    ops.initialize()
                    ops.prepare('uncertain-fixture', job_id=child, kind='fixture', profile=profile, prepared=prepared,
                        request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
                    ops.claim('uncertain-fixture')
                    if case == 'unknown_attempt':
                        ops.record_failure('uncertain-fixture', 1, FrameworkError('outcome_unknown', 'No response'))
            if case in {'integrity_child', 'authorization_child'}:
                with job_scope(db, child):
                    capture(db.conn, {'action':'seek_evidence'}, view,
                        FrameworkError('fixture_receipt_mismatch' if case == 'integrity_child' else 'fixture_authorization',
                            'Cannot authorize the original result', classification='integrity' if case == 'integrity_child' else 'authorization'), job_id=child)
            if case != 'orphaned_child':
                finish_job(db, child, status='blocked', error='Original child failure')
            failure = None if case == 'no_receipt' else capture(db.conn,
                {'action':'seek_evidence'}, view, FrameworkError('fixture_failure', 'Recorded task-local failure',
                    classification=case) if case in {'task_contract','state_changed','science','source_unavailable','authorization'}
                    else RuntimeError('Known isolated program failure'), job_id=parent)
            finish_job(db, parent, status='blocked', result={'failure':failure}, error='Preserved parent failure')
        money = RuntimeService(db.conn).budget()
        original = [dict(r) for r in db.fetchall('SELECT * FROM jobs WHERE job_id IN (?,?)', (parent,child))]
        with historical_scope(db.conn, 'foreign-round' if case == 'other_round' else None):
            allowed = {'isolated', 'orphaned_child', 'task_contract', 'state_changed', 'science', 'source_unavailable'}
            assert isolated_branch(db.conn, child) is (case in allowed)
            if case in allowed:
                tree.activate(db.conn, candidate['version_id'], reason='Continue independent authorized work', idempotency_key='isolated-route')
            else:
                with pytest.raises(FrameworkError, match='original|unknown'):
                    tree._no_pending(db.conn)
        assert [dict(r) for r in db.fetchall('SELECT * FROM jobs WHERE job_id IN (?,?)', (parent,child))] == original
        assert RuntimeService(db.conn).budget() == money
        if failure:
            assert not resolved(db.conn, failure)


@contextmanager
def authorized(research, *, required=False):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light', execution_context={'source': 'test', 'actor': 'bootstrap'})
    science = PolicyScienceService(db.conn); science.initialize()
    science.ensure_mandate(contract['version_id'], require_supplementary_search=required)
    with execution_scope(db, kind='policy', config=PLAN_CONFIG, budget_microusd=1_000_000) as execution:
        mandate = science.configure_research_tree(PLAN_CONFIG, execution['execution_id'])
        yield db, service, contract, science, mandate, execution


def chain(db, service, contract, science):
    preferred = idea(service, contract, 'preferred')
    sibling = idea(service, contract, 'untouched')
    tree.sync(db.conn)
    tree.activate(db.conn, preferred['version_id'], reason='Prioritize one scientific route',
                  priority=[preferred['version_id'], sibling['version_id']], idempotency_key='focus')
    approve(db, service, preferred)
    chosen = method(service, contract, preferred, 'method')
    approve(db, service, chosen)
    proposal = make_version(service, contract, 'proposal', {'title': 'A prospective bounded comparison',
        'problem': 'The contrast has not been measured.', 'gap': 'No controlled comparison exists.',
        'idea': 'Measure the declared contrast.', 'method': ['Measure each independent unit.'],
        'validation': ['Report every declared observation.'], 'rq_coverage': {'rq-1': 'direct'}},
        [chosen['version_id']])
    approve(db, service, proposal)
    science.advance_research_tree()
    payload = PlanAuthor(db).response({'upstream': [proposal], 'mandate_version': science.mandate()['mandate_version'],
        'author_contract_version': 'experiment-plan-design/v4', 'experimental_materials': {'target_rq_ids': ['rq-1']}})
    plan = make_version(service, contract, 'experiment_plan', payload, [proposal['version_id']])
    science.advance_research_tree()
    return plan, sibling


def report(science, plan):
    return {'status': 'plan_reviewed', 'version_id': plan['version_id'],
        'mandate_version': science.mandate()['mandate_version'], 'reason': 'The exact Plan was independently qualified.',
        'scope': 'Only the prospective design and its independent Review; no implementation or empirical result.',
        'idempotency_key': 'finish-plan'}


def test_plan_scope_adopts_current_review_policy_without_preconfigured_plan_selector(research):
    with authorized(research) as (db, service, contract, science, mandate, execution):
        assert active_policy(db.conn) == PLAN_POLICY
        assert mandate['authorization_scope'] == tree.PLAN_SCOPE
        assert not set(mandate['allowed_actions']) & set(EXPERIMENT_ACTIONS)
        assert not mandate.get('preparation_plan_version_id')
        assert tree.view(db.conn)['completion_target'] == 'plan_reviewed'
        records = [json.loads(row[0]) for row in db.conn.execute("SELECT result_json FROM research_commands WHERE kind='review_policy_change'")]
        assert records[-1]['policy_version'] == PLAN_POLICY
        assert records[-1]['model_calls_required'] == 0
        assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 0
        assert RuntimeService(db.conn).budget()['settled_cost_microusd'] == 0


@pytest.mark.parametrize('configuration', [
    {'authorization_scope': 'research_plan'},
    {'authorization_scope': 'research_plan', 'research_tree': PREP_CONFIG['research_tree']},
    {'authorization_scope': 'research_preparation', 'research_tree': PLAN_CONFIG['research_tree']},
    *[{**PLAN_CONFIG, key: {'unexpected': True}} for key in ('preparation', 'experiment', 'experiment_config', 'resource_grants')],
])
def test_mismatched_or_broader_plan_authority_does_not_initialize_tree(research, configuration):
    with pytest.raises(FrameworkError): tree.configure(research[0].conn, configuration)
    assert not tree.enabled(research[0].conn)


def test_existing_tree_and_frozen_execution_cannot_switch_goal(research):
    with authorized(research) as (db, _, _, _, _, execution):
        before = tree.view(db.conn)
        with pytest.raises(FrameworkError): tree.configure(db.conn, PREP_CONFIG, execution['execution_id'])
        with pytest.raises(FrameworkError): tree.configure(db.conn, PREP_CONFIG)
        assert tree.view(db.conn) == before


@pytest.mark.parametrize('action', EXPERIMENT_ACTIONS)
def test_plan_scope_rejects_all_implementation_and_experiment_actions(action):
    state = {'status': 'active', 'completion_target': 'plan_reviewed', 'active_branch_id': 'a', 'branches': [], 'active_version_ids': []}
    assert tree.action_errors(state, {'action': action}) == ['research_tree_plan_only']


def test_unreviewed_idea_can_be_selected_before_automatic_review(research):
    with authorized(research) as (db, service, contract, science, _, execution):
        first = idea(service, contract, 'first')
        sibling = idea(service, contract, 'other')
        saved_author(db, first, 'first-author'); saved_author(db, sibling, 'other-author')
        tree.sync(db.conn)
        assert pending(db.conn, service) == []
        view = snapshot(db.conn, protocol='research/offers-v2', execution_id=execution['execution_id'])
        offers = offers_from_view(view)
        focus = [o for o in offers if o.action == 'focus_candidate' and o.target_version == first['version_id'] and o.operation == 'activate_path']
        assert len(focus) == 1 and focus[0].enabled
        tree.activate(db.conn, first['version_id'], reason='Choose one unreviewed candidate', idempotency_key='first-focus')
        assert [p['version_id'] for p in pending(db.conn, service)] == [first['version_id']]
        assert next(b for b in tree.view(db.conn)['branches'] if b['artifact_id'] == 'other')['state'] == 'unexplored'


def test_first_qualified_plan_closes_tree_and_keeps_unexplored_sibling(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, sibling = chain(db, service, contract, science)
        approved = approve(db, service, plan)
        assert approved['qualification'] == 'eligible' and approved['completed_reviewers'] == 1
        mandate_before = science.mandate()['mandate_version']
        science.advance_research_tree()
        assert science.mandate()['mandate_version'] == mandate_before == plan['payload']['mandate_version']
        ready = tree.view(db.conn)
        assert ready['goal_ready_version_id'] == plan['version_id']
        assert tree.action_errors(ready, {'action': 'author_artifact', 'artifact_kind': 'idea'}) == ['research_tree_goal_ready']
        value = science.conclude(report(science, plan))
        before = db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        result = tree.complete(db.conn, value)
        assert result['status'] == 'plan_reviewed'
        assert tree.complete(db.conn, value) == result
        state = tree.view(db.conn)
        assert state['final_version_id'] == plan['version_id']
        assert next(b for b in state['branches'] if b['artifact_id'] == sibling['artifact_id'])['state'] == 'unexplored'
        assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == before
        assert not science.mandate().get('preparation_plan_version_id')
        with pytest.raises(FrameworkError) as error:
            tree.activate(db.conn, sibling['version_id'], reason='No second route after success', idempotency_key='too-late')
        assert error.value.code == 'research_tree_complete'


def test_completed_but_ineligible_plan_review_cannot_finish(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        qualification = approve(db, service, plan, overrides={'experimental_design': 'partial'})
        assert qualification['review_completed'] and qualification['qualification'] == 'ineligible'
        assert 'goal_ready_version_id' not in tree.view(db.conn)
        with pytest.raises(FrameworkError) as error: science.conclude(report(science, plan))
        assert error.value.code == 'plan_review_incomplete'
        assert tree.view(db.conn)['status'] == 'active'


@pytest.mark.parametrize('defect', [None, 'contract', 'requirement', 'receipt', 'execution', 'non_program'])
def test_program_handoff_reuses_exact_requirement_origin_without_inventing_search(research, defect):
    with authorized(research, required=True) as (db, service, contract, science, origin, _):
        chain(db, service, contract, science)
        current = science.mandate()
        assert current['mandate_version'] != origin['mandate_version']
        value = deepcopy(current)
        if defect:
            # Exercise the read-only proof against a corrupt/mismatched saved record.
            row = db.fetchone('SELECT data_json FROM policy_science_mandates WHERE mandate_version=?', (current['mandate_version'],))
            body = json.loads(row['data_json'])
            if defect == 'contract': body['topic_contract_version'] = 'foreign-contract'
            elif defect == 'requirement': body['require_supplementary_search'] = False
            elif defect == 'receipt': body['program_handoff']['command_idempotency_key'] = 'missing'
            elif defect == 'execution': body['program_handoff']['execution_id'] = 'missing'
            else: body['program_handoff']['protocol'] = 'not-a-program-handoff'
            science._save_mandate(body, current['previous_version'])
            db.conn.commit()
            value = science.mandate()
        result = completion(db.conn, value, mode='fake')
        assert not result['search_completed']
        if defect == 'requirement':
            assert result['status'] == 'not_required' and 'requirement_origin' not in result
        elif defect:
            assert not result['completed']
            assert result.get('requirement_origin', {}).get('mandate_version') != origin['mandate_version']
        else:
            assert result['requirement_origin']['mandate_version'] == origin['mandate_version']
            assert not result['completed']


def test_plan_tree_cannot_be_bypassed_by_omitting_frozen_scope_on_a_new_execution(research):
    with authorized(research) as (db, _, _, _, _, _):
        pass
    with execution_scope(db, kind='policy', config={'mode': 'fake'}, budget_microusd=1_000_000):
        with pytest.raises(FrameworkError) as error:
            tree.in_execution(db.conn)
        assert error.value.code == 'research_tree_authorization_conflict'


def test_plan_tree_reports_current_search_dispositions_with_exact_references():
    from tests.framework.test_plan_offer_contract import plan_view, add_plan
    view = plan_view()
    plan = add_plan(view, qualified=True)
    view['research_tree'] = {'completion_target': 'plan_reviewed', 'authorization_scope': 'research_plan',
        'status': 'active', 'active_branch_id': 'plan', 'active_version_ids': ['proposal-current', plan['version_id']],
        'goal_ready_version_id': plan['version_id'], 'branches': [], 'revision': 3, 'active_path_revision': 3}
    view['run_requirements'] = {'required': True, 'completed': False, 'search_completed': True,
        'disposition_contract': 'search-dispositions/groups-v1',
        'searches': [{'job_id': 'search-original', 'query': 'A bounded source lookup'}],
        'disposition_inputs': [{'job_id': 'search-original', 'query_key': 'original-query', 'original_search_job_id': 'search-original', 'hit_ids': []}]}
    offer = next(o for o in offers_from_view(view) if o.operation == 'plan_reviewed')
    assert offer.enabled and 'search_dispositions' in offer.task_schema['properties']
    alias = next(key for key, entry in offer.catalog.items() if entry['id'] == 'search-original')
    decision = offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Deliver the original source search disposition with the Plan.',
        'research_task': {'scope': 'Prospective Plan only.',
            'search_dispositions': [{'search_ref': alias, 'outcome': 'no_hits', 'reason': 'The original bounded search returned no records.'}]}})
    assert decision.parameters['search_dispositions'] == [{'search_job_id': 'search-original', 'outcome': 'no_hits',
        'reason': 'The original bounded search returned no records.', 'source_ids': []}]
    bad = deepcopy(view)
    bad['run_requirements']['search_completed'] = False
    bad['research_tree'].pop('goal_ready_version_id')
    bad['research']['artifacts'] = bad['research']['artifacts'][:1]
    assert all(not o.enabled for o in offers_from_view(bad) if o.action == 'author_artifact')


@pytest.mark.parametrize('search_timing', ['before_handoff', 'after_handoff'])
def test_plan_conclusion_verifies_original_search_across_program_handoff(research, search_timing):
    from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
    from tests.framework.test_policy_offer_integration import SearchDispositionPolicy
    from tests.framework.test_policy_run_requirements import NoHits, choose as search_choice
    with authorized(research, required=True) as (db, service, contract, science, origin, _):
        if search_timing == 'after_handoff':
            plan, _ = chain(db, service, contract, science)
    source = NoHits()
    result, _ = run_policy(db, ObservingPolicy(search_choice), steps=1, policy_config=PLAN_CONFIG, scout_search=source)
    assert len(source.requests) == 1 and result['run_requirements']['search_completed'], result
    if search_timing == 'before_handoff':
        with execution_scope(db, kind='policy', config=PLAN_CONFIG, budget_microusd=1_000_000):
            plan, _ = chain(db, service, contract, science)
    approve(db, service, plan)
    proof = completion(db.conn, science.mandate(), mode='fake')
    assert proof['search_completed'] and not proof['completed']
    original_search = proof['searches'][0]['job_id']
    def choose(observation):
        assert observation['run_requirements']['search_completed']
        return decision_for(observation, 'conclude', target_version=plan['version_id'],
            parameters={'status': 'plan_reviewed', 'scope': 'Only the independently reviewed prospective design.',
                        'limitations': ['The fixture search and design establish no empirical result.']})
    result, _ = run_policy(db, SearchDispositionPolicy(choose), steps=None, policy_config=PLAN_CONFIG, scout_search=source)
    assert result['status'] == 'plan_reviewed' and result['run_requirements']['completed'], result
    assert len(source.requests) == 1
    final = completion(db.conn, science.mandate(), mode='fake')
    assert final['completed'] and final['searches'][0]['job_id'] == original_search
    assert final['accepted_dispositions'][0]['search_job_id'] == original_search
    assert tree.view(db.conn)['status'] == 'plan_reviewed'


@pytest.mark.parametrize('target', ['plan_reviewed','plan_delivered'])
def test_plan_candidate_focus_is_work_even_at_candidate_capacity(research, monkeypatch, target):
    from edara.framework.policy.light import work_available
    monkeypatch.setitem(PLAN_CONFIG, 'research_tree', {'protocol':'priority-dfs/v1','completion_target':target})
    with authorized(research) as (db, service, contract, _, _, execution):
        idea(service, contract, 'capacity-first')
        idea(service, contract, 'capacity-second')
        tree.sync(db.conn)
        view = snapshot(db.conn, protocol='research/offers-v2', execution_id=execution['execution_id'])
        view['mandate']['candidate_max'] = 2
        view['mandate']['allowed_actions'] = ['inspect', 'focus_candidate', 'request_user_input']
        available = [o for o in offers_from_view(view) if o.enabled and o.action not in {'inspect', 'request_user_input'}]
        assert available and all(o.action == 'focus_candidate' and o.operation == 'activate_path' for o in available)
        assert work_available(view)


def test_saved_plan_scope_does_not_block_separate_human_authorization_command(research):
    with authorized(research) as (db, _, _, _, _, _):
        pass
    with execution_scope(db, kind='experiment_authorize', config={'mode': 'fake'}, budget_microusd=0):
        assert tree.in_execution(db.conn) is False
