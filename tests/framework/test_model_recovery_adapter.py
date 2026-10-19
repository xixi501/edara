"""P24-X18 contract cases through framework's real ledger, host and checkpoints."""
import asyncio
import base64
import hashlib
import json
from copy import deepcopy

import pytest

from edara.framework.providers.recovery_policy import AUTOMATIC_POLICY
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.runtime import host
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage import execution_maintenance as maintenance, model_recovery_adapter as adapter
from edara.framework.storage.resources import release_leaked_slot
from test_execution_maintenance import specification
from test_confirmed_unsent_recovery import advancing_sleep, enable, PROOF
import test_live_execution as fixture


def sender(monkeypatch, clock, outcomes):
    sent=[]
    async def send(prepared,profile):
        sent.append(prepared);clock.advance();outcome=outcomes[len(sent)-1]
        if outcome in {'unknown','legacy_unknown','rejection'}:
            error=FrameworkError('outcome_unknown','Model response unavailable after dispatch: ReadError')
            if outcome!='legacy_unknown':
                error.transfer_evidence={'request_fingerprint':prepared.request_fingerprint,'http_status':503 if outcome=='rejection' else 200,
                    'phase':'body','headers':{'x-request-id':'fixture-provider-request'},'error_type':'ReadError',
                    'partial_response_base64':'','received_bytes':0,'received_sha256':hashlib.sha256(b'').hexdigest()}
            raise error
        if outcome=='not_sent':raise FrameworkError('not_sent',PROOF)
        body={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'{"action":"stop","reason":"Offline fixture completed"}'}}],
              'usage':{'prompt_tokens':100,'completion_tokens':10,'total_tokens':110}}
        return RawModelResponse(status_code=200,headers={},body_base64=base64.b64encode(json.dumps(body).encode()).decode(),request_fingerprint=prepared.request_fingerprint)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    return sent


def start_unknown(tmp_path,monkeypatch,outcomes):
    enable(monkeypatch)
    repo,_,clock=fixture.live_workspace(tmp_path,monkeypatch)
    delays=advancing_sleep(monkeypatch,clock);sent=sender(monkeypatch,clock,outcomes);calls=AsyncCalls(repo)
    asyncio.run(host.run(repo,calls));repo.pause(True)
    row=calls.rows()[0]
    with repo.workspace.connection() as db:
        account=db.execute('SELECT account_id FROM operations WHERE operation_id=?',(row['operation_id'],)).fetchone()[0]
    release_leaked_slot(repo.workspace,account_id=account,operation_id=row['operation_id'],reason='Isolated fake sender ended; retain unknown money.')
    return repo,calls,clock,sent,delays


def authorize(repo,calls):
    spec=specification(repo);spec['unknown_operations']=[calls.rows()[0]['operation_id']];spec['enable_model_recovery']=True
    plan=maintenance.preview(repo,spec);receipt=maintenance.apply(repo,plan)
    assert plan['model_recovery_policy']==AUTOMATIC_POLICY and maintenance.apply(repo,plan)==receipt
    return plan


@pytest.mark.parametrize('cut',[None,'after_response_saved','after_settlement'])
def test_same_operation_original_hold_survives_new_settlement_and_restart(tmp_path,monkeypatch,cut):
    repo,calls,clock,sent,delays=start_unknown(tmp_path,monkeypatch,['legacy_unknown','ok'])
    original=deepcopy(calls.rows()[0]);hold=original['reserved_microusd'];plan=authorize(repo,calls)
    assert calls.rows()[0]['phase']=='outcome_unknown' and calls.rows()[0]['reserved_microusd']==hold
    assert calls.rows()[0]['send_count']==1
    repo.pause(False);cuts=[]
    def fault(at,op):
        if at==cut and not cuts:cuts.append(op);raise RuntimeError('checkpoint fault after captured response')
    calls.fault=fault
    if cut:
        with pytest.raises(RuntimeError):asyncio.run(host.run(repo,calls,resume=True))
    asyncio.run(host.run(repo,AsyncCalls(repo),resume=True))
    row=calls.rows()[0]
    assert row['send_count']==2 and len(sent)==2 and len({p.request_fingerprint for p in sent})==1
    assert row['attempts'][0]==original['attempts'][0] and row['attempts'][0]['phase']=='outcome_unknown'
    assert row['request']==original['request'] and row['reserved_microusd']==hold and row['cost_microusd']==140
    assert row['uncertain_attempts'][0]['status']=='billing_uncertain'
    assert calls.ledger.summary()['held_microusd']==hold and calls.ledger.summary()['spent_microusd']==140
    before=calls.rows();asyncio.run(host.run(repo,AsyncCalls(repo),resume=True));assert calls.rows()==before and len(sent)==2


def test_legacy_two_replacement_cap_and_all_unknown_holds_survive(tmp_path,monkeypatch):
    repo,calls,_,sent,delays=start_unknown(tmp_path,monkeypatch,['unknown','unknown','unknown'])
    hold=calls.rows()[0]['reserved_microusd'];authorize(repo,calls);repo.pause(False)
    asyncio.run(host.run(repo,calls,resume=True))
    row=calls.rows()[0];assert row['send_count']==3 and len(sent)==3
    assert row['reserved_microusd']==3*hold and len(row['uncertain_attempts'])==3
    assert all(r['phase']=='outcome_unknown' for r in row['attempts'])
    assert 5 in delays and 30 in delays
    asyncio.run(host.run(repo,AsyncCalls(repo),resume=True));assert len(sent)==3
    repo.pause(True)
    with pytest.raises(FrameworkError,match='cannot be reset'):authorize(repo,calls)


def test_presend_error_releases_only_new_reservation(tmp_path,monkeypatch):
    repo,calls,_,sent,_=start_unknown(tmp_path,monkeypatch,['unknown','not_sent','ok'])
    hold=calls.rows()[0]['reserved_microusd'];authorize(repo,calls);repo.pause(False)
    asyncio.run(host.run(repo,calls,resume=True))
    row=calls.rows()[0];assert [a['phase'] for a in row['attempts']]==['outcome_unknown','not_sent','received']
    assert row['reserved_microusd']==hold and row['cost_microusd']==140 and len(sent)==3


def test_old_hold_and_new_full_quote_must_fit_before_authorization(tmp_path,monkeypatch):
    repo,calls,_,sent,_=start_unknown(tmp_path,monkeypatch,['unknown'])
    row=calls.rows()[0];hold=row['reserved_microusd']
    with repo.workspace.transaction() as db:db.execute('UPDATE scopes SET limit_microusd=? WHERE scope_id=?',(2*hold-1,repo.root_task().budget_scope_id))
    with pytest.raises(FrameworkError,match='budget'):authorize(repo,calls)
    assert calls.rows()[0]==row and len(sent)==1


def test_http_rejection_evidence_does_not_get_unknown_replacement(tmp_path,monkeypatch):
    repo,calls,_,sent,_=start_unknown(tmp_path,monkeypatch,['rejection'])
    before=deepcopy(calls.rows()[0])
    with pytest.raises(FrameworkError,match='classification excludes'):authorize(repo,calls)
    assert calls.rows()[0]==before and len(sent)==1


def test_original_extract_checkpoint_submits_with_old_unknown_charge(tmp_path,monkeypatch):
    from live_candidate_fixture import LiveCandidateFixture
    from edara.framework.runtime.ownership import own_run
    f=LiveCandidateFixture(tmp_path,monkeypatch);a=f.dispatch('acquire');f.execute(a);task=f.dispatch('extract')
    original=f.send;failed=[]
    async def send(prepared,profile):
        if not failed:
            failed.append(prepared);f.sent.append(prepared);f.clock.advance()
            raise FrameworkError('outcome_unknown','Model response unavailable after dispatch: ReadError')
        return await original(prepared,profile)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    with pytest.raises(FrameworkError) as error:f.execute(task)
    f.repo.report_failure(task.task_id,error.value.code,str(error.value));f.repo.pause(True)
    with own_run(f.repo.root):pass
    row=next(r for r in f.calls.rows() if r['task_id']==task.task_id);before=deepcopy(row)
    with f.repo.workspace.connection() as db:account=db.execute('SELECT account_id FROM operations WHERE operation_id=?',(row['operation_id'],)).fetchone()[0]
    release_leaked_slot(f.repo.workspace,account_id=account,operation_id=row['operation_id'],reason='Closed fake transport; retained bill.')
    spec=specification(f.repo);spec['unknown_operations']=[row['operation_id']];spec['enable_model_recovery']=True
    plan=maintenance.preview(f.repo,spec);maintenance.apply(f.repo,plan)
    assert task.task_id in f.repo.observe().pending_task_ids
    f.clock.advance();f.repo.pause(False);f.execute(task)
    assert f.repo.receipt(task.task_id).status=='recorded'
    after=f.calls.ledger.row(row['operation_id']);assert after['send_count']==2
    assert after['request']==before['request'] and after['reserved_microusd']==before['reserved_microusd']
    assert after['attempts'][0]['phase']=='outcome_unknown'
    snapshot=f.calls.rows();f.reopen();f.execute(task);assert f.calls.rows()==snapshot


def test_enabled_native_boundary_recovers_later_unknown_with_independent_reservation(tmp_path,monkeypatch):
    from edara.framework.runtime.ownership import own_run
    repo,_,clock=fixture.live_workspace(tmp_path,monkeypatch)
    calls=AsyncCalls(repo);sent=sender(monkeypatch,clock,['legacy_unknown','ok','unknown','ok'])
    with pytest.raises(FrameworkError):fixture.invoke(calls,'first')
    repo.pause(True)
    with own_run(repo.root):pass
    with repo.workspace.connection() as db:account=db.execute("SELECT account_id FROM operations WHERE operation_id='first'").fetchone()[0]
    release_leaked_slot(repo.workspace,account_id=account,operation_id='first',reason='Closed fake initial transfer')
    authorize(repo,calls);clock.advance();repo.pause(False);fixture.invoke(calls,'first')
    first_hold=calls.ledger.row('first')['reserved_microusd']
    with pytest.raises(FrameworkError):fixture.invoke(calls,'second')
    second=calls.ledger.row('second');second_hold=second['reserved_microusd']
    with repo.workspace.connection() as db:
        assert adapter.binding(db,'second') and db.execute("SELECT slot_active FROM operations WHERE operation_id='second'").fetchone()[0]==0
    assert adapter.wait_for_task(repo,repo.root_task().task_id) is not None
    clock.advance();fixture.invoke(calls,'second')
    assert len(sent)==4 and calls.ledger.row('second')['send_count']==2
    assert calls.ledger.summary()['held_microusd']==first_hold+second_hold
    assert calls.ledger.summary()['spent_microusd']==280


def test_original_response_arrives_before_retry_no_new_send(tmp_path,monkeypatch):
    from edara.framework.providers.live import meter_response
    repo,calls,_,sent,_=start_unknown(tmp_path,monkeypatch,['legacy_unknown'])
    authorize(repo,calls);row=calls.rows()[0];profile=repo.live_config().models['policy']
    body={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'{"action":"stop","reason":"Recovered original response"}'}}],
          'usage':{'prompt_tokens':100,'completion_tokens':10,'total_tokens':110}}
    raw=RawModelResponse(status_code=200,headers={'x-request-id':'original-proof'},request_fingerprint=sent[0].request_fingerprint,body_base64=base64.b64encode(json.dumps(body).encode()).decode())
    calls.ledger.capture_raw(row['operation_id'],raw.model_dump(mode='json'))
    repo.pause(False);asyncio.run(host.run(repo,calls,resume=True))
    after=calls.rows()[0];assert after['send_count']==1 and len(sent)==1
    assert after['cost_microusd']==140 and after['reserved_microusd']==0 and after['uncertain_attempts']==[]
    assert after['uncertain_attempt_history'][0]['phase']=='outcome_unknown'


def test_money_rechecked_at_dispatch_without_mutating_unknown(tmp_path,monkeypatch):
    repo,calls,clock,sent,_=start_unknown(tmp_path,monkeypatch,['unknown'])
    authorize(repo,calls);row=deepcopy(calls.rows()[0]);hold=row['reserved_microusd']
    with repo.workspace.transaction() as db:db.execute('UPDATE scopes SET limit_microusd=? WHERE scope_id=?',(2*hold-1,repo.root_task().budget_scope_id))
    clock.advance();repo.pause(False)
    assert calls.ledger.claim(row['operation_id']).status=='waiting'
    assert calls.rows()[0]==row and len(sent)==1


def test_late_different_response_cannot_replace_committed_retry(tmp_path,monkeypatch):
    repo,calls,_,sent,_=start_unknown(tmp_path,monkeypatch,['unknown','ok'])
    authorize(repo,calls);repo.pause(False);asyncio.run(host.run(repo,calls,resume=True))
    before=deepcopy(calls.rows()[0]);different={**before['raw_response'],'headers':{'x-request-id':'late-other-attempt'}}
    with pytest.raises(FrameworkError,match='immutable raw response'):calls.ledger.capture_raw(before['operation_id'],different)
    assert calls.rows()[0]==before and len(sent)==2


def test_recorded_summary_unknown_reuses_exact_summary_identity(tmp_path,monkeypatch):
    from langchain_core.messages import HumanMessage
    from edara.framework.runtime.ownership import own_run
    from edara.framework.providers import live
    import test_capacity_pressure_summary as pressure
    repo,task,calls,model,middleware,clock=pressure.setup(tmp_path,monkeypatch)
    sent=pressure.sender(monkeypatch);state=pressure.first_request(repo,task,model,source_bytes=12000)
    clock.advance();asyncio.run(model.model_copy(update={'operation_id':state['pending_operation_id']}).ainvoke(pressure.messages_for(model,state)))
    state={**state,'messages':[*state['messages'],HumanMessage(content='New unconsumed continuation',id='next')],
        'call_sequence':2,'pending_operation_id':model.operation_prefix+'/2','prepared_context_operation_id':model.operation_prefix+'/2'}
    middleware.keep=('messages',0);original=live.send_raw;failed=[]
    async def interrupt(prepared,profile):
        if not failed and '/summary/' in prepared.capacity_decision['budget_snapshot']['operation_id']:
            failed.append(prepared);sent.append(prepared)
            raise FrameworkError('outcome_unknown','Model response unavailable after dispatch: ReadError')
        return await original(prepared,profile)
    monkeypatch.setattr(live,'send_raw',interrupt);clock.advance()
    with pytest.raises(FrameworkError):asyncio.run(middleware.abefore_model(state,None))
    row=next(r for r in calls.rows() if r['phase']=='outcome_unknown');before=deepcopy(row);repo.report_failure(task.task_id,'outcome_unknown','Model response unavailable after dispatch: ReadError');repo.pause(True)
    with own_run(repo.root):pass
    with repo.workspace.connection() as db:account=db.execute('SELECT account_id FROM operations WHERE operation_id=?',(row['operation_id'],)).fetchone()[0]
    release_leaked_slot(repo.workspace,account_id=account,operation_id=row['operation_id'],reason='Closed fake summary transport')
    spec=specification(repo);spec['unknown_operations']=[row['operation_id']];maintenance.apply(repo,maintenance.preview(repo,spec))
    clock.advance();repo.pause(False);result=asyncio.run(middleware.abefore_model(state,None))
    assert result['summary_operation_ids']==[row['operation_id']]
    now=calls.ledger.row(row['operation_id']);assert now['request']==before['request'] and now['send_count']==2
    assert now['reserved_microusd']==before['reserved_microusd'] and now['cost_microusd']==140
    previous=calls.rows();again=asyncio.run(middleware.abefore_model(state,None));assert again['summary_operation_ids']==result['summary_operation_ids']
    assert calls.rows()==previous and len(sent)==4


@pytest.mark.parametrize('campaign_blocked',[False,True])
def test_automatic_budget_denial_cannot_rollback_original_unknown(tmp_path,monkeypatch,campaign_blocked):
    from edara.framework.runtime.ownership import own_run
    from edara.framework.providers import live
    repo,_,clock=fixture.live_workspace(tmp_path,monkeypatch);calls=AsyncCalls(repo)
    sent=sender(monkeypatch,clock,['legacy_unknown','ok','unknown'])
    with pytest.raises(FrameworkError):fixture.invoke(calls,'first')
    repo.pause(True)
    with own_run(repo.root):pass
    with repo.workspace.connection() as db:account=db.execute("SELECT account_id FROM operations WHERE operation_id='first'").fetchone()[0]
    release_leaked_slot(repo.workspace,account_id=account,operation_id='first',reason='Closed isolated sender')
    authorize(repo,calls);clock.advance();repo.pause(False);fixture.invoke(calls,'first');original=live.send_raw
    async def denied(prepared,profile):
        with repo.workspace.transaction() as db:
            if campaign_blocked:db.execute('UPDATE campaigns SET blocked=1')
            else:
                used=db.execute('SELECT coalesce(sum(cost),0)+coalesce(sum(hold),0) FROM operations').fetchone()[0]
                db.execute('UPDATE scopes SET limit_microusd=? WHERE scope_id=?',(used,repo.root_task().budget_scope_id))
        return await original(prepared,profile)
    monkeypatch.setattr(live,'send_raw',denied)
    with pytest.raises(FrameworkError) as error:fixture.invoke(calls,'second')
    assert error.value.code=='outcome_unknown'
    row=calls.ledger.row('second');assert row['phase']=='outcome_unknown' and row['reserved_microusd']>0 and row['send_count']==1
    with repo.workspace.connection() as db:
        assert adapter.binding(db,'second') is None
        assert adapter.get(db,adapter.PREFIX+'blocked:second:1')
    assert len(sent)==3
