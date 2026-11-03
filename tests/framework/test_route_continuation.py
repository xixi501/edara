"""Terminal path defects continue without changing the old scientific outcome."""
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, now
from edara.framework.policy import research_tree as tree, technical_recovery as recovery
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.route_continuation import preview
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.policy import LIGHT_POLICY
from tests.framework.test_dfs_path_repair import revise_idea, history
from tests.framework.test_author_review_routing import saved_author
from tests.framework.test_research_dfs import method
from tests.framework.test_research_plan_tree import PLAN_CONFIG, chain
from tests.framework.test_research_versions import research


def terminal_fixture(research):
    db, service, contract = research
    ensure_schema(db)
    service.apply_review_policy(service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light', execution_context={'source': 'test', 'actor': 'bootstrap'})
    science = PolicyScienceService(db.conn)
    science.initialize(); science.ensure_mandate(contract['version_id'])
    runtime = RuntimeService(db.conn); runtime.initialize()
    config = {**PLAN_CONFIG, 'author_review_routing': 'author-review/v1'}
    parent = runtime.submit({'kind': 'policy', 'policy_run_id': 'old-policy'},
        idempotency_key='old-policy', source='cli', config=config, budget_microusd=1_000_000)
    eid = parent['execution_id']
    with execution_scope(db, kind='policy', execution_id=eid):
        science.configure_research_tree(config, eid)
        chain(db, service, contract, science)
        conclusion = science.conclude({'status': 'inconclusive', 'reason': 'The historical route was unreachable',
            'scope': 'Prospective planning only', 'mandate_version': science.mandate()['mandate_version'],
            'idempotency_key': 'historical-conclusion'})
        # Build a historical pre-fix record. The new entry point cannot publish
        # this conclusion once dependency repair is pending.
        updated = revise_idea(db, service, contract)
        replacement = method(service, contract, updated, 'saved-method')
        saved_author(db, replacement, identity='saved-method')
        tree.sync(db.conn)
        db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,"
            "config_sha256,config_json,execution_id,status,started_at,ended_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ('old-policy', str(db.path.parent), 'fake', 'fixture', 0, 1_000_000, parent['config_sha256'],
             canonical(parent['config']), eid, 'inconclusive', now(), now()))
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,"
            "decision_json,status,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ('old-terminal', 'old-policy', 1, 'old-terminal', digest({}), 'conclude', '{}', 'done', canonical(conclusion), now()))
        db.conn.commit()
        runtime.finish(eid, result={'status': 'inconclusive', 'run_id': 'old-policy', 'execution_id': eid})
    return db, service, science, runtime.get_execution(eid), replacement


def old_records(db, parent):
    result = history(db)
    for table, clause, args in (
        ('jobs', 'job_id=?', (parent['execution_id'],)),
        ('execution_state', 'execution_id=?', (parent['execution_id'],)),
        ('policy_runs', "policy_run_id='old-policy'", ()),
        ('policy_steps', "policy_run_id='old-policy'", ()),
        ('policy_science_conclusions', '1', ())):
        result[table] = [dict(r) for r in db.fetchall('SELECT * FROM '+table+' WHERE '+clause, args)]
    return result


def apply(db, parent, proposed, key='continue-route'):
    return recovery.apply(db.conn, parent['execution_id'], expected_preview_id=proposed['preview_id'],
        expected_control_revision=parent['control_revision'], idempotency_key=key,
        reason='User authorized continuation after verified dependency repair')


def test_continuation_preserves_terminal_history_and_pauses_a_bounded_successor(research):
    db, service, science, parent, replacement = terminal_fixture(research)
    before = old_records(db, parent)
    original = list(db.conn.iterdump())
    proposed = recovery.preview(db.conn, parent['execution_id'])
    assert proposed['recovery_kind'] == 'terminal_route_continuation'
    assert list(db.conn.iterdump()) == original
    budget = RuntimeService(db.conn).budget()
    receipt = apply(db, parent, proposed)
    successor = RuntimeService(db.conn).get_execution(receipt['successor_execution_id'])
    assert successor['status'] == 'paused' and successor['desired_control'] == 'pause'
    assert successor['budget']['limit_microusd'] == min(budget['available_microusd'], parent['budget']['available_microusd'])
    assert successor['config']['engineering_predecessor_execution_id'] == parent['execution_id']
    assert successor['command']['policy_run_id'] != 'old-policy'
    assert old_records(db, parent) == before
    assert RuntimeService(db.conn).budget() == budget
    assert apply(db, parent, proposed) == receipt
    assert not recovery.preview(db.conn, parent['execution_id'])['applicable']


def test_successor_repairs_then_reviews_saved_work_without_reauthoring(research):
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.execution.retained_liabilities import preview as liabilities
    from tests.framework.test_policy_research_loop import ControlledPolicyLoop, ObservingPolicy, TracingDispatcher
    db, service, science, parent, replacement = terminal_fixture(research)
    receipt = apply(db, parent, preview(db.conn, parent['execution_id']))
    runtime = RuntimeService(db.conn)
    successor = runtime.get_execution(receipt['successor_execution_id'])
    assert liabilities(db.conn, successor['config'])['valid']
    old_run = dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id='old-policy'"))
    runtime.control(successor['execution_id'], 'resume', expected_control_revision=successor['control_revision'],
        idempotency_key='explicit-resume')
    policy = ObservingPolicy(lambda _: pytest.fail('Existing saved Method must be reviewed before another Policy choice'))
    dispatcher = TracingDispatcher(db.path.parent, mode='fake', reviewers=fake_reviewers(db))
    versions = db.fetchone('SELECT COUNT(*) n FROM research_versions')['n']
    result = ControlledPolicyLoop(db.path.parent, policy, dispatcher, mode='fake', execute=True,
        audit_model=policy, max_steps=1, budget_microusd=successor['budget']['limit_microusd'],
        execution_id=successor['execution_id'], run_id=successor['command']['policy_run_id'], resume=True).run()
    assert result['status'] == 'paused'
    assert service.eligibility(replacement['version_id'])['qualification'] == 'eligible'
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == versions
    assert dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id='old-policy'")) == old_run
    assert runtime.get_execution(parent['execution_id'])['status'] == 'completed'
    assert liabilities(db.conn, successor['config'])['valid']


@pytest.mark.parametrize('defect', ['successful', 'no_repair', 'unknown', 'owner', 'no_funds'])
def test_continuation_refuses_nonrecoverable_or_unsettled_states(research, defect):
    db, service, science, parent, replacement = terminal_fixture(research)
    if defect == 'successful':
        db.execute('UPDATE jobs SET result=? WHERE job_id=?', (canonical({'status': 'plan_reviewed'}), parent['execution_id']))
    elif defect == 'no_repair':
        tree.repair_path(db.conn, tree.view(db.conn)['pending_repair'])
    elif defect == 'unknown':
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,cost_microusd,held_microusd,created_at,updated_at) VALUES('unknown','old','fixture','fake','fixed','unknown',1,'{}',0,0,'now','now')")
    elif defect == 'owner':
        db.execute("UPDATE execution_owner SET owner_id='active-owner',expires_at=9999999999 WHERE singleton=1")
    else:
        db.execute("UPDATE execution_scopes SET limit_microusd=0 WHERE scope_id='topic'")
    db.conn.commit()
    before = list(db.conn.iterdump())
    assert not recovery.preview(db.conn, parent['execution_id'])['applicable']
    assert list(db.conn.iterdump()) == before


def test_continuation_rejects_stale_preview_and_scope_or_source_escalation(research):
    db, service, science, parent, replacement = terminal_fixture(research)
    proposed = preview(db.conn, parent['execution_id'])
    runtime = RuntimeService(db.conn)
    for source, change, amount in [('system', {}, proposed['budget_microusd']),
                                  ('cli', {'mode': 'live'}, proposed['budget_microusd']),
                                  ('cli', {}, proposed['budget_microusd']+1)]:
        before = list(db.conn.iterdump())
        with pytest.raises(FrameworkError):
            runtime.submit(proposed['command'], config={**proposed['config'], **change}, source=source,
                budget_microusd=amount, idempotency_key='invalid-'+source+str(change)+str(amount))
        assert list(db.conn.iterdump()) == before
    contract = service.current_contract()
    revise_idea(db, service, contract, key='after-preview')
    tree.sync(db.conn)
    before = list(db.conn.iterdump())
    with pytest.raises(FrameworkError):
        apply(db, parent, proposed)
    assert list(db.conn.iterdump()) == before


def test_continuation_transaction_rolls_back_if_successor_cannot_pause(research, monkeypatch):
    db, service, science, parent, replacement = terminal_fixture(research)
    proposed = preview(db.conn, parent['execution_id'])
    before = list(db.conn.iterdump())
    def fail(*args, **kwargs):
        raise FrameworkError('fixture_pause_failure', 'No successor authority may escape a failed handoff')
    monkeypatch.setattr(RuntimeService, 'control', fail)
    with pytest.raises(FrameworkError, match='No successor'):
        apply(db, parent, proposed)
    assert list(db.conn.iterdump()) == before


def stopped_fixture(research, *, category='engineering'):
    from edara.framework.execution.context import job_scope
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.failure_recovery import capture
    from edara.framework.policy.research_observation import snapshot
    db, service, contract = research
    ensure_schema(db)
    service.apply_review_policy(service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light', execution_context={'source':'test','actor':'bootstrap'})
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract['version_id'])
    runtime = RuntimeService(db.conn); runtime.initialize()
    config = {**PLAN_CONFIG, 'author_review_routing':'author-review/v1'}
    parent = runtime.submit({'kind':'policy','policy_run_id':'old-policy'}, idempotency_key='old-policy',
        source='cli', config=config, budget_microusd=1_000_000)
    eid = parent['execution_id']
    with execution_scope(db, kind='policy', execution_id=eid):
        science.configure_research_tree(config,eid)
        plan, _ = chain(db,service,contract,science)
        saved_author(db,plan,identity='saved-plan')
        view = snapshot(db.conn,protocol='research/offers-v2',execution_id=eid)
        job = start_job(db,kind='fixture_broken_reader',phase='fixture',payload={})
        with job_scope(db,job):
            error = RuntimeError('An offline verified local read guard defect') if category=='engineering' else FrameworkError(
                'fixture_scientific_failure','Keep the scientific refusal',classification='science')
            failure = capture(db.conn,{'action':'seek_evidence'},view,error,job_id=job)
            finish_job(db,job,status='blocked',result={'failure':failure},error=str(error))
        db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,"
            "config_sha256,config_json,execution_id,status,started_at,ended_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ('old-policy',str(db.path.parent),'fake','fixture',0,1_000_000,parent['config_sha256'],
             canonical(parent['config']),eid,'stopped',now(),now()))
        db.conn.commit()
        runtime.control(eid,'stop',expected_control_revision=0,idempotency_key='engineering-stop')
    return db,service,science,runtime.get_execution(eid),plan,failure,view


def test_stopped_engineering_successor_preserves_terminal_and_bounds_replan_authority(research):
    from edara.framework.policy.failure_recovery import current, blocked
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_policy_research_loop import ControlledPolicyLoop, ObservingPolicy, TracingDispatcher
    db,service,science,parent,plan,failure,view = stopped_fixture(research)
    before=old_records(db,parent); money=RuntimeService(db.conn).budget()
    proposed=recovery.preview(db.conn,parent['execution_id'])
    assert proposed['applicable'],proposed
    assert proposed['pending_repair']['failure_ids']==[failure['failure_id']]
    receipt=apply(db,parent,proposed)
    rt=RuntimeService(db.conn); successor=rt.get_execution(receipt['successor_execution_id'])
    assert old_records(db,parent)==before and rt.budget()==money
    assert successor['budget']['limit_microusd']==min(money['available_microusd'],parent['budget']['available_microusd'])
    rt.control(successor['execution_id'],'resume',expected_control_revision=successor['control_revision'],idempotency_key='resume-new')
    with execution_scope(db,kind='policy',execution_id=successor['execution_id']):
        projected=current(db.conn,view)
        assert projected[0]['engineering_repair_authorized']
        assert not blocked({'task_failures':projected},'seek_evidence',None,[])
        rt.control(successor['execution_id'],'pause',expected_control_revision=successor['control_revision']+1,idempotency_key='pause-after-projection')
    paused=rt.get_execution(successor['execution_id'])
    rt.control(successor['execution_id'],'resume',expected_control_revision=paused['control_revision'],idempotency_key='resume-for-review')
    policy=ObservingPolicy(lambda _: pytest.fail('Review the saved Plan before another Policy decision'))
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',reviewers=fake_reviewers(db))
    versions=db.fetchone('SELECT COUNT(*) n FROM research_versions')['n']
    result=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,audit_model=policy,
        max_steps=1,budget_microusd=successor['budget']['limit_microusd'],execution_id=successor['execution_id'],
        run_id=successor['command']['policy_run_id'],resume=True).run()
    assert result['status']=='paused',result
    assert service.eligibility(plan['version_id'])['qualification']=='eligible'
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n']==versions
    assert service.get_version(plan['version_id'])['version_id']==plan['version_id']
    after=old_records(db,parent)
    for name, records in before.items():
        assert after[name][:len(records)]==records


@pytest.mark.parametrize('defect',['science','unknown','active_owner','no_funds','unacknowledged_stop'])
def test_stopped_continuation_rejects_nonengineering_or_unreconciled_state(research,defect):
    db,_,_,parent,_,_,_=stopped_fixture(research,category='science' if defect=='science' else 'engineering')
    if defect=='unknown':
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,cost_microusd,held_microusd,created_at,updated_at) VALUES('unknown','old','fixture','fake','fixed','unknown',1,'{}',0,0,'now','now')")
    elif defect=='active_owner':db.execute("UPDATE execution_owner SET owner_id='active',expires_at=9999999999 WHERE singleton=1")
    elif defect=='no_funds':db.execute("UPDATE execution_scopes SET limit_microusd=0 WHERE scope_id='topic'")
    elif defect=='unacknowledged_stop':db.execute("UPDATE execution_state SET acknowledged_revision=0 WHERE execution_id=?",(parent['execution_id'],))
    db.conn.commit();before=list(db.conn.iterdump())
    assert not recovery.preview(db.conn,parent['execution_id'])['applicable']
    assert list(db.conn.iterdump())==before


def test_new_source_can_inspect_but_cannot_run_old_engineering_authority(research, monkeypatch):
    from edara.framework.policy.route_continuation import repaired_failure_ids
    from edara.framework.domain.contracts import FrameworkError
    db,_,_,parent,_,failure,_ = stopped_fixture(research)
    receipt = apply(db, parent, recovery.preview(db.conn, parent['execution_id']))
    rt = RuntimeService(db.conn)
    successor = rt.get_execution(receipt['successor_execution_id'])
    monkeypatch.setattr('edara.framework.execution.retained_liabilities.active_config', lambda _: successor['config'])
    assert repaired_failure_ids(db.conn) == {failure['failure_id']}
    monkeypatch.setattr('edara.framework.version.source_version', lambda: 'different-repair-source')
    count = db.conn.total_changes
    assert repaired_failure_ids(db.conn) == set()
    assert db.conn.total_changes == count
    rt.control(successor['execution_id'], 'resume', expected_control_revision=successor['control_revision'],
               idempotency_key='resume-wrong-source')
    with execution_scope(db, kind='policy', execution_id=successor['execution_id']):
        with pytest.raises(FrameworkError, match='exact frozen repair source'):
            repaired_failure_ids(db.conn)
