"""Closed Policy steps retire their unfinished R2 work, never their evidence."""
from types import SimpleNamespace
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.failure_recovery import stale_work, supersede_stale_work
from edara.framework.policy import technical_recovery
from edara.framework.p1a.db import now
from tests.framework.test_execution_operations import db, _prepared, _raw


def stale_audit(db, execution, *, role='audit_job_id', transport='settled', run='stale-run', historical=False):
    ensure_schema(db)
    if not historical:
        db.execute('INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,'
            'config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (run, str(db.path.parent), 'fake', 'fixture', 0, 200_000, execution['config_sha256'], 'running', now(), execution['execution_id']))
        db.conn.commit()
    root = start_job(db, kind='policy_audit', phase='policy', payload={'closed_step': run})
    with job_scope(db, root):
        child = start_job(db, kind='policy_audit', phase='policy', payload={'original_audit': run})
        with job_scope(db, child):
            profile, prepared = _prepared()
            ops = OperationService(db.conn)
            ops.initialize()
            op = 'op-' + run
            ops.prepare(op, job_id=child, kind='fixture', profile=profile, prepared=prepared,
                request={'system': 'system', 'user': 'user', 'prepared': prepared.model_dump(mode='json')})
            if transport != 'prepared':
                ops.claim(op)
                if transport == 'unknown':
                    ops.record_failure(op, 1, FrameworkError('outcome_unknown', 'Interrupted delivery'))
                elif transport in {'settled', 'billing_unknown'}:
                    ops.capture_raw(op, 1, _raw(prepared, usage=transport == 'settled'))
                    ops.process_saved(op)
            finish_job(db, child, status='blocked', error='execution_paused')
    finish_job(db, root, status='done', result={'original_child': child})
    for number, status in ([(-1, 'stale')] if historical else [(0, 'stale'), (1, 'done')]):
        db.execute('INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,'
            'observation_json,action,decision_json,status,' + role + ',created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (run + str(number), run, number, run + str(number), digest({}), '{}', 'decide', '{}', status,
             root if status == 'stale' else None, now()))
    db.conn.commit()
    return root, child, op


def loop(db, run='stale-run'):
    return SimpleNamespace(db=db, runtime=RuntimeService(db.conn), run_id=run)


def saved(db, table):
    return [dict(r) for r in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]


@pytest.mark.parametrize('role', ['decision_job_id', 'audit_job_id', 'action_job_id'])
@pytest.mark.parametrize('transport', ['settled', 'prepared'])
def test_stale_job_tree_closes_once_preserving_paid_raw_steps_and_money(db, role, transport):
    with execution_scope(db, kind='policy', budget_microusd=200_000) as execution:
        root, child, op = stale_audit(db, execution, role=role, transport=transport)
        tables = ['policy_steps', 'calls', 'execution_attempts', 'execution_raw_responses', 'execution_settlements']
        before = {t: saved(db, t) for t in tables}
        money = RuntimeService(db.conn).budget()
        assert stale_work(db.conn, 'stale-run') == [{'step_id': 'stale-run0', 'root_job_id': root}]
        supersede_stale_work(loop(db))
        assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (child,))['status'] == 'failed'
        assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (root,))['status'] == 'done'
        assert {t: saved(db, t) for t in tables} == before
        assert RuntimeService(db.conn).budget() == money
        receipt = json.loads(db.fetchone("SELECT payload FROM events WHERE kind='scientific_work_superseded'")['payload'])
        assert any(j['job_id'] == child and j['status'] == 'blocked' and j['error'] == 'execution_paused' for j in receipt['prior_jobs'])
        assert not receipt['holds_released'] and receipt['next_action'] == 'reobserve'
        events = saved(db, 'events')
        supersede_stale_work(loop(db))
        assert saved(db, 'events') == events and not stale_work(db.conn, 'stale-run')


@pytest.mark.parametrize('transport', ['active', 'unknown', 'billing_unknown'])
def test_stale_is_not_permission_to_discard_uncertain_operations(db, transport):
    with execution_scope(db, kind='policy', budget_microusd=200_000) as execution:
        stale_audit(db, execution, transport=transport)
        original = list(db.conn.iterdump())
        with pytest.raises(FrameworkError, match='Reconcile'):
            supersede_stale_work(loop(db))
        assert list(db.conn.iterdump()) == original


@pytest.mark.parametrize('control', ['pause', 'stop'])
def test_stale_cleanup_obeys_control_and_does_not_rewrite_current_steps(db, control):
    with execution_scope(db, kind='policy', budget_microusd=200_000) as execution:
        stale_audit(db, execution)
        runtime = RuntimeService(db.conn)
        db.execute("UPDATE policy_steps SET status='paused' WHERE step=0")
        db.conn.commit()
        supersede_stale_work(loop(db))
        assert not db.fetchone("SELECT 1 FROM events WHERE kind='scientific_work_superseded'")
        db.execute("UPDATE policy_steps SET status='stale' WHERE step=0")
        db.conn.commit()
        runtime.control(execution['execution_id'], control, expected_control_revision=execution['control_revision'], idempotency_key=control)
        before = saved(db, 'jobs')
        with pytest.raises(FrameworkError):
            supersede_stale_work(loop(db))
        assert saved(db, 'jobs') == before


@pytest.mark.parametrize('transport', ['settled', 'prepared'])
def test_historical_handoff_preview_apply_preserves_completed_step_and_resumes_once(db, transport):
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', budget_microusd=200_000) as execution:
        root, child, op = stale_audit(db, execution, transport=transport)
        runtime.finish(execution['execution_id'], 'failed', result={'status': 'dispatch_failed'}, error='Blocked original work')
    tables = ['policy_steps', 'calls', 'execution_attempts', 'execution_raw_responses', 'execution_settlements']
    before = {t: saved(db, t) for t in tables}
    money = runtime.budget()
    changes = db.conn.total_changes
    proposed = technical_recovery.preview(db.conn, execution['execution_id'])
    assert proposed['applicable'] and proposed['recovery_kind'] == 'stale_work', proposed
    assert db.conn.total_changes == changes
    args = dict(expected_preview_id=proposed['preview_id'], expected_control_revision=proposed['control_revision'],
        idempotency_key='recover-closed-step', reason='Preserve the finished publication and retire obsolete work')
    db.execute("UPDATE jobs SET error='Updated original diagnostic' WHERE job_id=?", (child,))
    db.conn.commit()
    with pytest.raises(FrameworkError, match='preview changed'):
        technical_recovery.apply(db.conn, execution['execution_id'], **args)
    proposed = technical_recovery.preview(db.conn, execution['execution_id'])
    args['expected_preview_id'] = proposed['preview_id']
    receipt = technical_recovery.apply(db.conn, execution['execution_id'], **args)
    assert technical_recovery.apply(db.conn, execution['execution_id'], **args) == receipt
    assert runtime.get_execution(execution['execution_id'])['status'] == 'paused'
    assert {t: saved(db, t) for t in tables} == before and runtime.budget() == money
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (child,))['status'] == 'blocked'
    assert receipt['prior_failure']['root_job']['error'] == 'Blocked original work'
    runtime.control(execution['execution_id'], 'resume', expected_control_revision=receipt['control_revision'], idempotency_key='resume-original')
    with execution_scope(db, kind='policy', execution_id=execution['execution_id']):
        supersede_stale_work(loop(db))
    assert {t: saved(db, t) for t in tables} == before and runtime.budget() == money
    assert saved(db, 'policy_steps')[1]['status'] == 'done'


@pytest.mark.parametrize('fault', [None, 'unknown', 'active_child', 'stop', 'scope', 'budget_changed'])
def test_completed_step_handoff_requires_quiescent_reconciled_original_scope(db, fault):
    runtime = RuntimeService(db.conn)
    config = {'authorization_scope':'research_plan','research_tree':{'completion_target':'plan_reviewed'}}
    if fault == 'scope':
        config['authorization_scope'] = 'preparation'
    with execution_scope(db,kind='policy',budget_microusd=200_000,config=config) as execution:
        root,child,op=stale_audit(db,execution,transport='unknown' if fault=='unknown' else 'settled')
        finish_job(db,child,status='done',result={'original_operation':op})
        runtime.finish(execution['execution_id'],'failed',result={'status':'dispatch_failed'},error='Local observation interrupted')
    assert not stale_work(db.conn,'stale-run')
    if fault=='active_child':
        db.execute("UPDATE jobs SET status='running' WHERE job_id=?",(child,));db.conn.commit()
    if fault=='stop':
        db.execute("UPDATE execution_state SET desired_control='stop' WHERE execution_id=?",(execution['execution_id'],));db.conn.commit()
    before={t:saved(db,t) for t in ('policy_steps','calls','execution_attempts','execution_raw_responses','execution_settlements')}
    proposed=technical_recovery.preview(db.conn,execution['execution_id'])
    if fault not in {None,'budget_changed'}:
        assert not proposed['applicable'],proposed
        return
    assert proposed['applicable'] and proposed['recovery_kind']=='completed_step_handoff',proposed
    args=dict(expected_preview_id=proposed['preview_id'],expected_control_revision=proposed['control_revision'],
              idempotency_key='recover-local-handoff',reason='Verified repair of local handoff')
    if fault=='budget_changed':
        runtime.grant('topic',100_000,idempotency_key='later-budget',reason='Explicit extra budget')
        with pytest.raises(FrameworkError,match='preview changed'):
            technical_recovery.apply(db.conn,execution['execution_id'],**args)
        return
    receipt=technical_recovery.apply(db.conn,execution['execution_id'],**args)
    assert technical_recovery.apply(db.conn,execution['execution_id'],**args)==receipt
    assert runtime.get_execution(execution['execution_id'])['status']=='paused'
    assert {t:saved(db,t) for t in before}==before
    assert receipt['prior_failure']['root_job']['error']=='Local observation interrupted'


def test_foreign_worker_cannot_retire_original_stale_work(db):
    with execution_scope(db, kind='policy', budget_microusd=200_000) as original:
        stale_audit(db, original)
    with execution_scope(db, kind='policy', budget_microusd=200_000):
        with pytest.raises(FrameworkError, match='original Policy worker'):
            supersede_stale_work(loop(db))


def test_stale_observation_preserves_an_original_reconsiderable_source_consumer(db):
    from edara.framework.policy import atom_evidence
    with execution_scope(db, kind='policy', budget_microusd=200_000) as execution:
        root, child, op = stale_audit(db, execution, role='action_job_id')
        atom_evidence.initialize(db.conn)
        request = {'target': {'need_id': 'original-need'}, 'queries': ['original query']}
        decision = {'action': 'seek_evidence', 'parameters': {'evidence_target': request['target'], 'queries': request['queries']}}
        db.execute('INSERT INTO policy_evidence_rounds(job_id,need_id,ordinal,request_json,query_count,status,created_at) VALUES(?,?,?,?,?,?,?)',
            (root, 'original-need', 1, canonical(request), 1, 'running', now()))
        db.execute("UPDATE policy_steps SET decision_json=? WHERE step=0", (canonical(decision),))
        db.conn.commit()
        before = saved(db, 'jobs')
        assert not stale_work(db.conn, 'stale-run')
        supersede_stale_work(loop(db))
        assert saved(db, 'jobs') == before
        assert atom_evidence.pending_source_step(db.conn, {'step_id': 'stale-run0', 'status': 'stale'})


@pytest.mark.parametrize('verdict', ['pass', 'partial'])
def test_completed_original_review_recovery_releases_routing_without_changing_the_vote(db, monkeypatch, verdict):
    from edara.framework.policy.research_tree import _no_pending
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.reviews import run_bundle, recover_bundle, evaluate_bundle
    from tests.framework.test_research_recovery import _bundle, _suite
    response = FakeStageClient.response
    def original_vote(self, request):
        value = response(self, request)
        if verdict == 'partial':
            value['items']['rq:primary'].update(verdict='partial', required_changes=['Preserve the independent negative.'])
        return value
    monkeypatch.setattr(FakeStageClient, 'response', original_vote)
    with execution_scope(db, kind='review', budget_microusd=200_000):
        reviewers = _suite(db, crash=True)
        parent = start_job(db, kind='policy_review_version', phase='policy_actions', payload={'fixture': 'actual Policy scope'})
        with job_scope(db, parent):
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)['status'] == 'unavailable'
        finish_job(db, parent, status='done', result={'bundle_id': bundle, 'review_status': 'unavailable'})
        attempt = dict(db.fetchone('SELECT * FROM research_review_attempts'))
        assert db.fetchone('SELECT parent_job_id FROM jobs WHERE job_id=?', (attempt['job_id'],))['parent_job_id'] == parent
        with pytest.raises(FrameworkError, match='original unknown'):
            _no_pending(db.conn)
    with execution_scope(db, kind='review_recovery', budget_microusd=200_000):
        recover_bundle(db, bundle)
        completed = run_bundle(db, bundle, _suite(db))
        assert completed['review_completed']
        assert completed['status'] == ('pass' if verdict == 'pass' else 'needs_revision')
        original_jobs = saved(db, 'jobs')
        money = RuntimeService(db.conn).budget()
        _no_pending(db.conn)
        assert saved(db, 'jobs') == original_jobs
        assert RuntimeService(db.conn).budget() == money
        assert dict(db.fetchone('SELECT * FROM research_review_attempts WHERE attempt_id=?', (attempt['attempt_id'],))) == attempt
        assert evaluate_bundle(db.conn, bundle) == completed
