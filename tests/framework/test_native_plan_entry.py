"""Fresh native intake/round adoption -> actual Policy action, without transport."""
from pathlib import Path
import socket
import sqlite3
import threading
import time

import pytest

from edara.framework.bench import aiib
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import has_table
from edara.framework.p1a.db import Database
from edara.framework.policy import delivery, research_rounds, research_tree
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.loop import PolicyLoop
from edara.framework.research.service import ResearchService
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_aiib_native import prepared, options
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher
from tests.framework.test_topic_batch import ManualWorkers


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Native entry tests may not call a network or model')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)


def bootstrap_case(prepared, tmp_path, ordinal, goal):
    config = {'research_tree':{'protocol':'priority-dfs/v1', 'completion_target':goal},
              'policy_guidance_version':'goal-context/v6', 'rubric_policy':'stage-rubrics/v7'}
    entry = aiib.load_batch(prepared)['entries'][ordinal]
    result = aiib.bootstrap_case(prepared, entry, tmp_path/'cohort', config,
                                mode='fake', bootstrap_options=options())
    assert result['status'] == 'bootstrapped'
    return result


def workers(*, barrier=None):
    selected = []

    class FirstAction(ObservingPolicy):
        def __init__(self, workspace):
            super().__init__(lambda _: None)
            self.workspace = workspace

        def select(self, offers, observation, **kwargs):
            assert not self.selections, 'The fixture must finish after one actual action'
            assert observation['research_tree']['completion_target'] in {'plan_reviewed','plan_delivered'}
            if barrier:
                barrier.wait(timeout=15)
            offer = next(o for o in offers if o['enabled'] and o['action'] == 'request_user_input')
            value = OfferSelection(offer_id=offer['offer_id'], reason='The intended measurement setting needs clarification.',
                research_task={'status':'needs_user_decision',
                    'question':'Which prospective measurement setting should this study target?',
                    'options':['Repeated measurements within each unit', 'Independent units at each measurement'],
                    'independent_work_remaining':False})
            self.selections.append(value.model_dump(mode='json'))
            selected.append({'workspace':str(self.workspace), 'round_id':observation['topic_core']['round_id'],
                             'goal':observation['research_tree']['completion_target'], 'thread':threading.get_ident()})
            return value

    def factory(workspace, config):
        db = Database(Path(workspace)/'research.db')
        policy = FirstAction(workspace)
        return Runtime(policy, policy, TracingDispatcher(workspace, mode='fake'), memory=db, config=config)

    return PolicyWorkerManager(runtime_factory=factory), selected


def read_execution(case, identity):
    with sqlite3.connect((Path(case['workspace'])/'research.db').as_uri()+'?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        return RuntimeService(conn).get_execution(identity)


def verify_first_action(case, identity, goal):
    db = Database(Path(case['workspace'])/'research.db')
    try:
        execution = RuntimeService(db.conn).get_execution(identity)
        assert execution['status'] == 'waiting', execution
        assert execution['result']['status'] == 'needs_user_decision', execution['result']
        assert not execution['error']
        assert research_tree.configuration(db.conn)['completion_target'] == goal
        receipt = research_rounds.active(db.conn)
        assert receipt['request']['completion_target'] == goal
        assert execution['config']['round_id'] == receipt['round_id']
        steps = db.fetchall('SELECT action,status FROM policy_steps')
        assert [(s['action'], s['status']) for s in steps] == [('request_user_input', 'done')]
        assert db.fetchone('SELECT COUNT(*) n FROM policy_runs')['n'] == 1
        budget = RuntimeService(db.conn).budget()
        assert budget['limit_microusd'] == aiib.CAP and budget['outstanding_hold_microusd'] == 0
        assert not has_table(db.conn, 'execution_attempts') or db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 0
        assert not db.fetchone('SELECT 1 FROM research_versions')
        return receipt['round_id']
    finally:
        db.close()


@pytest.mark.parametrize('goal', ['plan_reviewed','plan_delivered'])
def test_native_bootstrap_round_and_first_policy_action_single(prepared, tmp_path, goal):
    case = bootstrap_case(prepared, tmp_path, 0, goal)
    manager, selected = workers()
    started = manager.start(Path(case['workspace']), case['config'], idempotency_key='first-action')
    deadline = time.monotonic()+20
    while manager.active(started['policy_run_id']) and time.monotonic()<deadline:
        time.sleep(.01)
    assert not manager.active(started['policy_run_id'])
    verify_first_action(case, started['execution_id'], goal)
    assert len(selected) == 1


@pytest.mark.parametrize('goals', [('plan_reviewed','plan_reviewed'), ('plan_delivered','plan_delivered'),
                                  ('plan_reviewed','plan_delivered')])
def test_native_bootstrap_round_and_first_policy_action_parallel(prepared, tmp_path, goals):
    cases = [bootstrap_case(prepared, tmp_path, i, goal) for i,goal in enumerate(goals)]
    manager, selected = workers(barrier=threading.Barrier(2))
    batch = BatchService(tmp_path/'registry.db', worker_manager=manager)
    batch.create({'batch_id':'native-entry', 'max_active_topics':2, 'authorized_total_microusd':2*aiib.CAP,
        'entries':[{'entry_id':'case-'+str(i), 'workspace':c['workspace'], 'allocation_microusd':aiib.CAP,
                    'config':c['config']} for i,c in enumerate(cases)], 'accounts':[], 'resources':[]}, idempotency_key='create')
    try:
        deadline = time.monotonic()+25
        while time.monotonic()<deadline:
            state = batch.tick('native-entry')
            if all(e['runtime_status'] in {'waiting','failed'} and not manager.active(e['policy_run_id']) for e in state['entries']):
                break
            time.sleep(.01)
        assert len(selected) == 2, state
        assert len({s['thread'] for s in selected}) == 2
        identities = []
        for case, goal, entry in zip(cases, goals, state['entries'], strict=True):
            assert entry['pending_user_requests'] and not entry['error']
            identities.append(verify_first_action(case, entry['execution_id'], goal))
        assert len(set(identities)) == 2
        assert len({e['execution_id'] for e in state['entries']}) == 2
    finally:
        batch.close()


@pytest.mark.parametrize('goal', ['plan_reviewed','plan_delivered'])
def test_pre_step_error_is_visible_and_exports_exact_execution_while_other_topic_continues(prepared, tmp_path, monkeypatch, goal):
    cases = [bootstrap_case(prepared, tmp_path, i, goal) for i in range(2)]
    failed_path = str(Path(cases[0]['workspace'])/'research.db')
    original = PolicyScienceService.configure_research_tree

    def fail_one(science, *args, **kwargs):
        path = science.conn.execute('PRAGMA database_list').fetchone()[2]
        if path == failed_path:
            raise FrameworkError('fixture_initialization_failure', 'Saved <initialization> cause')
        return original(science, *args, **kwargs)

    monkeypatch.setattr(PolicyScienceService, 'configure_research_tree', fail_one)
    manager, selected = workers()
    batch = BatchService(tmp_path/'registry.db', worker_manager=manager)
    batch.create({'batch_id':'early-error', 'max_active_topics':2, 'authorized_total_microusd':2*aiib.CAP,
        'entries':[{'entry_id':'case-'+str(i), 'workspace':c['workspace'], 'allocation_microusd':aiib.CAP,
                    'config':c['config']} for i,c in enumerate(cases)], 'accounts':[], 'resources':[]}, idempotency_key='create')
    try:
        deadline = time.monotonic()+25
        while time.monotonic()<deadline:
            state = batch.tick('early-error')
            if all(e['runtime_status'] in {'waiting','failed'} and not manager.active(e['policy_run_id']) for e in state['entries']):
                break
            time.sleep(.01)
        failed, good = state['entries']
        assert failed['runtime_status'] == 'failed'
        assert failed['error'] == 'Saved <initialization> cause'
        assert failed['error_code'] == 'fixture_initialization_failure'
        assert not failed['goal_verified'] and not failed['delivery_verified']
        assert len(selected) == 1
        verify_first_action(cases[1], good['execution_id'], goal)
        value = delivery.load(cases[0]['workspace'], policy_run_id=failed['policy_run_id'])
        assert value['policy_run'] is None
        assert value['execution']['execution_id'] == failed['execution_id']
        assert value['execution']['error'] == failed['error']
        assert value['execution']['result']['error_code'] == failed['error_code']
        assert value['delivery_status'] == 'partial'
        assert any(d['code']=='policy_run_not_started' for d in value['diagnostics'])
        assert not value['artifacts'] and not value['qualified_plan_version_ids']
        assert 'Saved &lt;initialization&gt; cause' in delivery.render_html(value)
        assert delivery.load(cases[0]['workspace'])['execution']['execution_id'] == failed['execution_id']
        with pytest.raises(FrameworkError) as absent:
            delivery.load(cases[0]['workspace'], policy_run_id='never-owned-policy')
        assert absent.value.code == 'policy_run_missing'
        assert not read_execution(cases[0], failed['execution_id'])['result'].get('delivery_error')
    finally:
        batch.close()


def test_existing_native_round_cannot_be_retargeted_by_initializer(prepared, tmp_path):
    from edara.framework.bench.ideabench_run import initialize_research
    case = bootstrap_case(prepared, tmp_path, 0, 'plan_reviewed')
    db = Database(Path(case['workspace'])/'research.db')
    try:
        before = list(db.conn.iterdump())
        config = {**case['config'], 'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_delivered'}}
        with pytest.raises(FrameworkError) as denied:
            initialize_research(case['workspace'], config, case_id=case['case_id'],
                contract_version=ResearchService(db.conn).current_contract()['version_id'],
                seed_hashes=[d['sha256'] for d in aiib.load_batch(prepared)['entries'][0]['documents']],
                reason='A conflicting goal must not mutate this round.', artifact_root=Path(case['workspace']).parents[1])
        assert denied.value.code == 'benchmark_attempt_changed'
        assert list(db.conn.iterdump()) == before
    finally:
        db.close()


def test_direct_policy_entry_keeps_identity_and_original_error_before_first_row(prepared, tmp_path, monkeypatch):
    case = bootstrap_case(prepared, tmp_path, 0, 'plan_delivered')

    def fail(*args, **kwargs):
        raise FrameworkError('fixture_pre_step_failure', 'An exact direct-entry failure')

    monkeypatch.setattr(PolicyScienceService, 'configure_research_tree', fail)
    result = PolicyLoop(case['workspace'], object(), TracingDispatcher(case['workspace'], mode='fake'),
        mode='fake', config=case['config'], budget_microusd=aiib.CAP).run()
    assert result['status'] == 'dispatch_failed'
    assert result['error_code'] == 'fixture_pre_step_failure'
    assert result.get('delivery') and not result.get('delivery_error')
    value = delivery.load(case['workspace'], policy_run_id=result['run_id'])
    assert value['policy_run'] is None
    assert value['execution']['execution_id'] == result['execution_id']
    assert 'command' not in value['execution'] and 'config' not in value['execution']
    assert value['execution']['result']['error'] == 'An exact direct-entry failure'


def test_default_delivery_does_not_hide_new_pre_step_failure_behind_older_policy_row(prepared, tmp_path, monkeypatch):
    case = bootstrap_case(prepared, tmp_path, 0, 'plan_delivered')
    manager, _ = workers()
    first = manager.start(Path(case['workspace']), case['config'], idempotency_key='first-action')
    deadline = time.monotonic()+20
    while manager.active(first['policy_run_id']) and time.monotonic()<deadline:
        time.sleep(.01)
    verify_first_action(case, first['execution_id'], 'plan_delivered')

    def fail(*args, **kwargs):
        raise FrameworkError('fixture_new_execution_failure', 'The newer execution failed before recording its Policy row')

    monkeypatch.setattr(PolicyScienceService, 'configure_research_tree', fail)
    second = PolicyLoop(case['workspace'], object(), TracingDispatcher(case['workspace'], mode='fake'),
        mode='fake', config=case['config'], budget_microusd=aiib.CAP).run()
    assert second['status'] == 'dispatch_failed'
    implicit = delivery.load(case['workspace'])
    assert implicit['policy_run'] is None
    assert implicit['execution']['execution_id'] == second['execution_id']
    assert implicit['execution']['result']['error_code'] == 'fixture_new_execution_failure'
    prior = delivery.load(case['workspace'], policy_run_id=first['policy_run_id'])
    assert prior['policy_run']['policy_run_id'] == first['policy_run_id']
    assert prior['execution']['execution_id'] == first['execution_id']
    assert prior['execution']['status'] == 'waiting'


def test_saved_result_error_is_readable_when_execution_error_column_is_empty(prepared, tmp_path):
    case = bootstrap_case(prepared, tmp_path, 0, 'plan_delivered')
    manager = ManualWorkers()
    batch = BatchService(tmp_path/'registry.db', worker_manager=manager)
    batch.create({'batch_id':'saved-error', 'max_active_topics':1, 'authorized_total_microusd':aiib.CAP,
        'entries':[{'entry_id':'only', 'workspace':case['workspace'], 'allocation_microusd':aiib.CAP,
                    'config':case['config']}], 'accounts':[], 'resources':[]}, idempotency_key='create')
    try:
        item = batch.tick('saved-error')['entries'][0]
        manager.finish(item, 'failed', {'status':'dispatch_failed', 'error':'Original saved result failure',
                                      'error_code':'fixture_saved_result'})
        db = Database(Path(case['workspace'])/'research.db')
        try:
            before = list(db.conn.iterdump())
            assert RuntimeService(db.conn).get_execution(item['execution_id'])['error'] is None
            projected = batch.snapshot('saved-error')['entries'][0]
            assert projected['error'] == 'Original saved result failure'
            assert projected['error_code'] == 'fixture_saved_result'
            value = delivery.load(case['workspace'], policy_run_id=item['policy_run_id'])
            assert value['execution']['error'] is None
            assert value['execution']['result']['error'] == projected['error']
            assert 'Original saved result failure' in delivery.render_html(value)
            assert list(db.conn.iterdump()) == before
        finally:
            db.close()
    finally:
        batch.close()
