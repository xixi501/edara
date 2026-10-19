"""Same native run/checkpoint/request after an explicit bounded maintenance grant."""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime import host
from edara.framework.runtime.ownership import own_run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage import execution_maintenance as maintenance
from edara.framework.storage.resources import ResourceLedger
from edara.framework.version import source_version
from test_confirmed_unsent_recovery import enable, advancing_sleep, PROOF
import test_live_execution as fixture


def specification(repo, operations=(), tasks=()):
    with repo.workspace.connection() as db:
        source = repo._info(db)['source_version']
    return {'from_source':source,'original_runtime':maintenance.runtime_identity(),
        'original_inventory':maintenance.inventory(Path(maintenance.__file__).parents[2]),
        'compatible_changes':{},'reason':'Confirmed pre-HTTP service interruption diagnosed.',
        'repair_evidence':'Isolated transport and saved-request identity checks passed; authorize one retry.',
        'unsent_operations':list(operations),'remote_batch_tasks':list(tasks)}


def exhausted(tmp_path, monkeypatch):
    enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = fixture.install_sender(monkeypatch, *[FrameworkError('not_sent',PROOF) for _ in range(4)],
        ('{"action":"stop","reason":"Offline reviewed fixture completion"}','stop',10))
    advancing_sleep(monkeypatch,clock)
    calls=AsyncCalls(repo)
    asyncio.run(host.run(repo,calls))
    repo.pause(True)
    return repo,calls,sent,clock


@pytest.mark.parametrize('interrupt',[False,True])
def test_exhausted_same_operation_grant_replay_and_accounting(tmp_path,monkeypatch,interrupt):
    repo,calls,sent,clock=exhausted(tmp_path,monkeypatch)
    original=deepcopy(calls.rows()); op=original[0]['operation_id']
    plan=maintenance.preview(repo,specification(repo,[op]))
    receipt=maintenance.apply(repo,plan)
    assert maintenance.apply(repo,plan)==receipt
    assert calls.rows()==original and len(sent)==4
    repo.pause(False)
    cuts=[]
    def fault(at,operation):
        if interrupt and at=='after_response_saved' and not cuts:
            cuts.append(operation); raise RuntimeError('saved response before settlement')
    calls.fault=fault
    if interrupt:
        with pytest.raises(RuntimeError,match='saved response'):
            asyncio.run(host.run(repo,calls,resume=True))
    result=asyncio.run(host.run(repo,AsyncCalls(repo),resume=True))
    assert result['observation']['stopped']
    row=calls.rows()[0]
    assert row['operation_id']==op and row['send_count']==5
    assert row['attempts'][:4]==original[0]['attempts']
    assert row['request']==original[0]['request']
    assert len(sent)==5 and len({p.request_fingerprint for p in sent})==1
    assert row['cost_microusd']==140 and row['reserved_microusd']==0
    assert len(row['consumed_by'])==1
    before=calls.rows()
    asyncio.run(host.run(repo,AsyncCalls(repo),resume=True))
    assert calls.rows()==before and len(sent)==5
    assert maintenance.apply(repo,plan)==receipt


def test_single_grant_is_not_renewed_by_restart(tmp_path,monkeypatch):
    repo,calls,sent,clock=exhausted(tmp_path,monkeypatch)
    op=calls.rows()[0]['operation_id']
    plan=maintenance.preview(repo,specification(repo,[op])); maintenance.apply(repo,plan)
    retry=fixture.install_sender(monkeypatch,FrameworkError('not_sent',PROOF))
    repo.pause(False)
    asyncio.run(host.run(repo,calls,resume=True))
    assert calls.rows()[0]['send_count']==5 and len(retry)==1
    for _ in range(2):
        maintenance.apply(repo,plan)
        result=asyncio.run(host.run(repo,calls,resume=True))
        assert result['resource_waits'][repo.root_task().task_id]['automatic_retries_exhausted']
    assert len(retry)==1 and calls.ledger.summary()['spent_microusd']==0
    repo.pause(True)
    with pytest.raises(FrameworkError,match='same repair evidence'):
        maintenance.preview(repo,specification(repo,[op]))


@pytest.mark.parametrize('change',['database','checkpoint','dependency','scientific_file','active_owner','unknown','received'])
def test_maintenance_rejects_stale_or_ineligible_targets(tmp_path,monkeypatch,change):
    repo,calls,_,_=exhausted(tmp_path,monkeypatch)
    op=calls.rows()[0]['operation_id']; spec=specification(repo,[op]); plan=maintenance.preview(repo,spec)
    if change=='database':
        with repo.workspace.transaction() as db: db.execute("INSERT INTO metadata VALUES ('fixture-change','1')")
    elif change=='checkpoint':
        import sqlite3
        with sqlite3.connect(repo.root/'checkpoints.sqlite') as db: db.execute('CREATE TABLE changed(value)')
    elif change=='dependency':
        spec['original_runtime']['python']=[0,0,0]
    elif change=='scientific_file':
        spec['original_inventory']['framework/domain/science.py']='changed'
        spec['compatible_changes']['framework/domain/science.py']='Cannot authorize science reinterpretation here.'
    elif change in {'unknown','received'}:
        with repo.workspace.transaction() as db:
            db.execute('UPDATE operations SET phase=? WHERE operation_id=?',('outcome_unknown' if change=='unknown' else 'received',op))
    if change=='active_owner':
        with own_run(repo.root), pytest.raises(FrameworkError): maintenance.apply(repo,plan)
    elif change in {'dependency','scientific_file','unknown','received'}:
        with pytest.raises(FrameworkError): maintenance.preview(repo,spec)
    else:
        with pytest.raises(FrameworkError,match='preview changed'): maintenance.apply(repo,plan)
    assert calls.rows()[0]['send_count']==4


@pytest.mark.parametrize('legacy',[False,True])
def test_source_binding_switch_keeps_original_in_receipt(tmp_path,monkeypatch,legacy):
    from test_execution_source_proof import frozen_specification
    repo,calls,_,_=exhausted(tmp_path,monkeypatch)
    spec=frozen_specification(repo,calls,tmp_path,legacy=legacy)
    plan=maintenance.preview(repo,spec)
    receipt=maintenance.apply(repo,plan)
    assert receipt['plan']['from_source']==spec['from_source']
    assert receipt['plan']['source_proof']['inventory_sha256']==maintenance.sha(spec['original_inventory'])
    assert receipt['plan']['source_proof']['layout']==('framework_with_legacy_recovery' if legacy else 'framework')
    repo.verify_source_version()
    assert maintenance.apply(repo,plan)==receipt
    monkeypatch.setattr('edara.framework.storage.run_repository.source_version',lambda:spec['from_source'])
    with pytest.raises(FrameworkError) as failure: repo.verify_source_version()
    assert failure.value.code=='source_version_mismatch'


def test_saved_acquire_failure_replays_to_submission_without_resending(tmp_path,monkeypatch):
    from live_candidate_fixture import LiveCandidateFixture
    from test_remote_batch_feedback import install_batch
    from edara.framework.storage import readonly_tools
    fixture_live=LiveCandidateFixture(tmp_path,monkeypatch)
    repo=fixture_live.repo; task=fixture_live.dispatch('acquire')
    state=install_batch(fixture_live,monkeypatch)
    handler=readonly_tools.remote_batch_feedback
    monkeypatch.setattr(readonly_tools,'remote_batch_feedback',lambda *args:None)
    with pytest.raises(FrameworkError) as error: fixture_live.execute(task)
    repo.report_failure(task.task_id,error.value.code,str(error.value))
    monkeypatch.setattr(readonly_tools,'remote_batch_feedback',handler)
    repo.pause(True)
    with own_run(repo.root): pass
    before=deepcopy(fixture_live.calls.rows())
    plan=maintenance.preview(repo,specification(repo,tasks=[task.task_id]))
    maintenance.apply(repo,plan)
    assert task.task_id in repo.observe().pending_task_ids
    assert fixture_live.calls.rows()==before
    repo.pause(False); fixture_live.execute(task)
    assert state['corrected'] and repo.receipt(task.task_id).status=='recorded'
    rows=fixture_live.calls.rows()
    for original in before:
        now=next(r for r in rows if r['operation_id']==original['operation_id'])
        assert now['send_count']==original['send_count'] and now['cost_microusd']==original['cost_microusd']
    with repo.workspace.connection() as db:
        assert db.execute('SELECT code FROM failures WHERE run_id=? AND task_id=?',(repo.run_id,task.task_id)).fetchone()[0]==error.value.code
    snapshot=fixture_live.calls.rows(); fixture_live.reopen(); fixture_live.execute(task)
    assert fixture_live.calls.rows()==snapshot


def test_recovered_task_new_failure_is_not_hidden(tmp_path,monkeypatch):
    repo,_,_,_=exhausted(tmp_path,monkeypatch); task=repo.root_task()
    repo.report_failure(task.task_id,'invalid_model_output','original failure')
    with repo.workspace.transaction() as db:
        db.execute('INSERT INTO metadata VALUES (?,?)',(maintenance.PREFIX+'task:'+task.task_id,'{"receipt":"fixture"}'))
        assert maintenance.recovered_task(db,task.task_id)
    repo.report_failure(task.task_id,'source_delivery','new failure remains blocking')
    with repo.workspace.connection() as db:
        assert not maintenance.recovered_task(db,task.task_id)
        assert db.execute('SELECT message FROM failures WHERE run_id=? AND task_id=?',(repo.run_id,task.task_id)).fetchone()[0]=='original failure'


def test_unrelated_unknown_and_scopes_unchanged(tmp_path,monkeypatch):
    repo,calls,_,_=exhausted(tmp_path,monkeypatch)
    op=calls.rows()[0]['operation_id']
    with repo.workspace.transaction() as db:
        original=dict(db.execute('SELECT * FROM operations WHERE operation_id=?',(op,)).fetchone())
        unknown={**original,'operation_id':op+'/unrelated-unknown','phase':'outcome_unknown','hold':123,'send_count':1}
        keys=','.join(unknown); marks=','.join('?' for _ in unknown)
        db.execute(f'INSERT INTO operations ({keys}) VALUES ({marks})',tuple(unknown.values()))
        scopes=[tuple(r) for r in db.execute('SELECT * FROM scopes ORDER BY scope_id')]
    plan=maintenance.preview(repo,specification(repo,[op])); maintenance.apply(repo,plan)
    with repo.workspace.connection() as db:
        assert dict(db.execute('SELECT * FROM operations WHERE operation_id=?',(unknown['operation_id'],)).fetchone())==unknown
        assert [tuple(r) for r in db.execute('SELECT * FROM scopes ORDER BY scope_id')]==scopes
        assert dict(db.execute('SELECT * FROM operations WHERE operation_id=?',(op,)).fetchone())==original
    assert calls.ledger.claim(unknown['operation_id']).status=='unknown'


def test_apply_rollback_cannot_leave_partial_grant(tmp_path,monkeypatch):
    repo,calls,_,_=exhausted(tmp_path,monkeypatch)
    op=calls.rows()[0]['operation_id']
    with repo.workspace.transaction() as db:
        db.execute("CREATE TRIGGER fixture_abort BEFORE UPDATE OF source_version ON runs BEGIN SELECT RAISE(ABORT,'interrupted apply'); END")
    plan=maintenance.preview(repo,specification(repo,[op]))
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError,match='interrupted apply'): maintenance.apply(repo,plan)
    with repo.workspace.connection() as db:
        assert not db.execute('SELECT 1 FROM metadata WHERE key LIKE ?',(maintenance.PREFIX+'%',)).fetchone()
    assert calls.ledger.confirmed_unsent_recovery(repo.root_task().task_id)['exhausted']


def test_max_available_keeps_original_wire_and_budget_after_grant(tmp_path,monkeypatch):
    original_config=fixture.config
    def maximum_config():
        config=original_config()
        models={role:model.model_copy(update={'capacity_policy':'max_available/v1',
            'capability_checked_on':'2026-10-19','reasoning_in_output':True,'parameters':{},
            'max_output_tokens':70000,'context_window':200000}) for role,model in config.models.items()}
        return config.model_copy(update={'models':models})
    monkeypatch.setattr(fixture,'config',maximum_config)
    repo,calls,sent,_=exhausted(tmp_path,monkeypatch)
    first=deepcopy(calls.rows()[0]); op=first['operation_id']
    assert first['request']['prepared_call']['capacity_decision']
    plan=maintenance.preview(repo,specification(repo,[op])); maintenance.apply(repo,plan)
    repo.pause(False)
    asyncio.run(host.run(repo,calls,resume=True))
    now=calls.rows()[0]
    assert now['send_count']==5 and len(sent)==5 and now['request']==first['request']
    assert len({p.request_fingerprint for p in sent})==1
    assert now['cost_microusd']==140 and now['reserved_microusd']==0
