"""Native HTTP write gate and durable waiting, using synthetic sockets."""
import json
import pytest
import test_agent_connection_recovery as c
from edara.agent import connection_recovery as recovery
from edara.agent.call_journal import CallOutcomeUnknown
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate, StateStoreError
from edara.agent.run_control import control_batch
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient


@pytest.fixture(autouse=True)
def budget_scope():
    LLMClient.clear_budget()
    yield
    LLMClient.clear_budget()


def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(c,'CODECS',(*c.CODECS,recovery.CODEC))
    monkeypatch.setattr(c,'VALIDATORS',c.VALIDATORS | {'connection_recovery':recovery.validate_recovery_transition})
    now=[1000.0]
    original=recovery.ConnectionRecovery
    monkeypatch.setattr(recovery,'ConnectionRecovery',lambda s,k:original(s,k,clock=lambda:now[0],sleep=lambda n:now.__setitem__(0,now[0]+n)))
    store=c.create(tmp_path,monkeypatch,limit=120)
    ledger=LLMBudgetLedger(c.model._policy(),tmp_path/'billing.json')
    call,_=c.model.prepare(store)
    return store,ledger,call,now


def test_failed_handshake_reuses_one_reservation_and_dispatches_before_write(tmp_path,monkeypatch):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'tls_once',proxy=True)
    from edara.llm.https_connection import TrackedHTTPSConnection
    original=TrackedHTTPSConnection.send
    def send(self,data):
        result=original(self,data)
        if not self._in_tunnel:assert store.view().get('model_calls',call)['phase']=='dispatched'
        return result
    monkeypatch.setattr(TrackedHTTPSConnection,'send',send)
    with store:
        value=c.transport(store,ledger,proxy=True).obtain(call)
        assert state['connects']==2 and now[0]==1001
        assert len(ledger.receipt()['attempts'])==1
        assert store.view().get('connection_recovery',call)['attempts']==2
        assert store.verify()['verdict']=='passed'
        writes=len(state['writes'])
        assert c.transport(store,ledger).obtain(call)==value and len(state['writes'])==writes


def test_wait_exhaustion_reopen_and_single_explicit_resume(tmp_path,monkeypatch):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'tcp_all')
    with store:
        with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        row=store.view().get('connection_recovery',call)
        assert row['deadline']==1600 and now[0]==1600 and not state['writes']
        assert store.view().get('model_calls',call)['phase']=='prepared'
        count=state['connects']
        store.commit(store.head(),control_batch(store,status='paused',reason_code='connection_unavailable',created_at=c.NOW))
        assert store.verify()['verdict']=='passed'
    with AgentStateStoreV2.open(tmp_path,codecs=c.CODECS,validators=c.VALIDATORS,writable=True) as store:
        ledger=LLMBudgetLedger(c.model._policy(),tmp_path/'billing.json')
        store.commit(store.head(),control_batch(store,status='running',reason_code='resumed',created_at=c.NOW))
        with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        assert state['connects']==count+1
        with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        assert state['connects']==count+1 and len(ledger.receipt()['attempts'])==1
        assert store.view().get('connection_recovery',call)['deadline']==1600


@pytest.mark.parametrize('failure',['write','headers','body','redirect'])
def test_possible_send_never_retries(tmp_path,monkeypatch,failure):
    store,ledger,call,_=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,failure)
    with store:
        with pytest.raises(c.LLMError):c.transport(store,ledger).obtain(call)
        assert store.view().get('model_calls',call)['phase']=='dispatched'
        with pytest.raises(CallOutcomeUnknown):c.transport(store,ledger).obtain(call)
        assert state['connects']==1


def test_dispatch_commit_failure_prevents_request_bytes(tmp_path,monkeypatch):
    store,ledger,call,_=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'none')
    from edara.agent.call_journal import ModelCallJournal
    monkeypatch.setattr(ModelCallJournal,'dispatch',lambda *_:(_ for _ in ()).throw(StateStoreError('write gate failed')))
    with store:
        with pytest.raises(StateStoreError,match='write gate failed'):c.transport(store,ledger).obtain(call)
        assert not state['writes'] and store.view().get('model_calls',call)['phase']=='prepared'


def test_native_call_cannot_bypass_https_write_gate(tmp_path,monkeypatch):
    store,ledger,call,_=setup(tmp_path,monkeypatch)
    runner=c.model.transport(store,ledger)
    with store:
        with pytest.raises(StateStoreError,match='write gate'):runner.obtain(call)
        assert not ledger.receipt()['attempts']


def test_wait_record_cannot_reset_deadline(tmp_path,monkeypatch):
    store,ledger,call,_=setup(tmp_path,monkeypatch)
    c.sockets(monkeypatch,'tcp_all')
    with store:
        with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        row=store.view().get('connection_recovery',call)
        row.update(first_failure_at=2000,deadline=2600)
        with pytest.raises(StateStoreError):
            store.commit(store.head(),CommitBatch((StateUpdate('connection_recovery',call,store.put_object('connection_recovery',row)),)))


@pytest.mark.parametrize('boundary',[1001.0,1600.0])
def test_clock_crossing_wait_boundary_never_sleeps_negative(tmp_path,monkeypatch,boundary):
    store,_,call,_=setup(tmp_path,monkeypatch)
    with store:
        manager=recovery.ConnectionRecovery(store,call)
        manager.before_attempt()
        manager.finish('failed',TimeoutError())
        row=manager.row()
        manager.save(row | dict(next_attempt_at=boundary))
        ticks=iter((boundary-.02,boundary-.01,boundary+.01))
        manager.clock=lambda:next(ticks,boundary+.01)
        sleeps=[]
        def sleep(seconds):
            assert 0<seconds<=1
            sleeps.append(seconds)
        manager.sleep=sleep
        if boundary==1600:
            with pytest.raises(recovery.ConnectionUnavailable):manager.before_attempt()
            assert manager.row()['attempts']==1
        else:
            manager.before_attempt()
            assert manager.row()['attempts']==2
            manager.finish('success')
        assert len(sleeps)==1
        assert manager.row()['deadline']==1600
        assert store.view().get('model_calls',call)['phase']=='prepared'
        assert store.verify()['verdict']=='passed'


def test_certificate_error_is_not_automatically_retried(tmp_path,monkeypatch):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'cert')
    with store:
        with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        assert state['connects']==1 and now[0]==1000 and not state['writes']
        assert store.view().get('connection_recovery',call)['phase']=='blocked'


@pytest.mark.parametrize('failure',['none','tcp_all'])
def test_interrupt_during_wait_preserves_deadline_and_reservation(tmp_path,monkeypatch,failure):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'tcp_all')
    factory=recovery.ConnectionRecovery
    def interrupted(s,k):
        manager=factory(s,k)
        manager.sleep=lambda _:(_ for _ in ()).throw(KeyboardInterrupt())
        return manager
    monkeypatch.setattr(recovery,'ConnectionRecovery',interrupted)
    with store:
        with pytest.raises(KeyboardInterrupt):c.transport(store,ledger).obtain(call)
        assert store.view().get('connection_recovery',call)['deadline']==1600
        request=store.view().get('model_calls',call)['request_ref']
    now[0]=1500 if failure=='none' else 1599
    monkeypatch.setattr(recovery,'ConnectionRecovery',factory)
    state=c.sockets(monkeypatch,failure)
    with AgentStateStoreV2.open(tmp_path,codecs=c.CODECS,validators=c.VALIDATORS,writable=True) as store:
        ledger=LLMBudgetLedger(c.model._policy(),tmp_path/'billing.json')
        store.commit(store.head(),control_batch(store,status='running',reason_code='resumed',created_at=c.NOW))
        if failure=='none':c.transport(store,ledger).obtain(call)
        else:
            with pytest.raises(recovery.ConnectionUnavailable):c.transport(store,ledger).obtain(call)
        assert state['connects']==1 and len(ledger.receipt()['attempts'])==1
        assert store.view().get('model_calls',call)['request_ref']==request
        assert store.view().get('connection_recovery',call)['deadline']==1600
        assert store.verify()['verdict']=='passed'


def test_crash_after_dispatch_before_write_remains_unknown(tmp_path,monkeypatch):
    store,ledger,call,_=setup(tmp_path,monkeypatch)
    state=c.sockets(monkeypatch,'none')
    from edara.agent.call_journal import ModelCallJournal
    original=ModelCallJournal.dispatch
    def crash(self,key):
        original(self,key)
        raise KeyboardInterrupt()
    monkeypatch.setattr(ModelCallJournal,'dispatch',crash)
    with store:
        with pytest.raises(KeyboardInterrupt):c.transport(store,ledger).obtain(call)
        assert not state['writes']
        with pytest.raises(CallOutcomeUnknown):c.transport(store,ledger).obtain(call)


def test_new_process_resumes_wait_and_saved_response_without_new_reservation(tmp_path):
    import subprocess,sys
    from pathlib import Path
    code='''
import sys,os,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import pytest
import test_agent_unsent_recovery as t
c,r=t.c,t.recovery
m=pytest.MonkeyPatch();path=Path(sys.argv[2]);mode=sys.argv[3]
if mode=='interrupt':
    store,ledger,call,now=t.setup(path,m)
    factory=r.ConnectionRecovery
    def factory_interrupt(s,k):
        value=factory(s,k);value.sleep=lambda _:os._exit(73);return value
    m.setattr(r,'ConnectionRecovery',factory_interrupt)
    c.sockets(m,'tcp_all')
    c.transport(store,ledger).obtain(call)
else:
    c.CODECS=(*c.CODECS,r.CODEC)
    c.VALIDATORS=c.VALIDATORS|{'connection_recovery':r.validate_recovery_transition}
    original=r.ConnectionRecovery
    m.setattr(r,'ConnectionRecovery',lambda s,k:original(s,k,clock=lambda:1100,sleep=lambda _:None))
    with t.AgentStateStoreV2.open(path,codecs=c.CODECS,validators=c.VALIDATORS,writable=True) as store:
        call=store.view().references('model_calls')[0][0]
        ledger=t.LLMBudgetLedger(c.model._policy(),path/'billing.json')
        sockets=c.sockets(m,'none')
        c.transport(store,ledger).obtain(call)
        print(json.dumps(dict(connections=sockets['connects'],attempts=len(ledger.receipt()['attempts']),
            deadline=store.view().get('connection_recovery',call)['deadline'],audit=store.verify()['verdict'])))
'''
    args=[sys.executable,'-B','-c',code,str(Path(__file__).parent),str(tmp_path)]
    first=subprocess.run([*args,'interrupt'],capture_output=True,text=True,timeout=30)
    assert first.returncode==73,first.stderr
    for phase,count in [('continue',1),('saved',0)]:
        result=subprocess.run([*args,phase],capture_output=True,text=True,timeout=30)
        assert result.returncode==0,result.stderr
        assert json.loads(result.stdout)==dict(connections=count,attempts=1,deadline=1600,audit='passed')


@pytest.mark.parametrize('underfunded', [False, True])
def test_saved_unsent_reservation_survives_runtime_billing_floor_change(tmp_path, monkeypatch, underfunded):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    from edara.agent.cooperative_pause import PauseRequested
    from edara.agent.store_v2 import ObjectRef
    from contextlib import contextmanager
    runner = c.transport(store, ledger)
    with store:
        original_check = recovery.ConnectionRecovery
        def stop_before_send(s, k):
            manager = original_check(s, k)
            manager.before_attempt = lambda: (_ for _ in ()).throw(PauseRequested())
            return manager
        monkeypatch.setattr(recovery, 'ConnectionRecovery', stop_before_send)
        with pytest.raises(PauseRequested):
            runner.obtain(call)
        request_ref = store.view().get('model_calls', call)['request_ref']
        original = ledger.receipt()['attempts'][0]
        assert store.view().get('model_calls', call)['phase'] == 'prepared'
    monkeypatch.setattr(recovery, 'ConnectionRecovery', original_check)
    sockets = c.sockets(monkeypatch, 'none')
    with AgentStateStoreV2.open(tmp_path, codecs=c.CODECS, validators=c.VALIDATORS, writable=True) as store:
        ledger = LLMBudgetLedger(c.model._policy(), tmp_path/'billing.json')
        runner = c.transport(store, ledger)
        runner.client.billing_prompt_token_upper_bound = original['input_token_upper_bound'] + 5000
        runner.client.billing_completion_token_upper_bound = original['output_token_limit'] + 100
        bounds = (runner.client.billing_prompt_token_upper_bound, runner.client.billing_completion_token_upper_bound)
        if underfunded:
            # Simulate a larger serialized envelope without altering saved history or the ledger.
            build = runner.client._build_payload
            count = [0]
            def oversized(*args, **kwargs):
                result = build(*args, **kwargs)
                count[0] += 1
                if count[0] > 1:
                    result['extra'] = 'x' * original['input_token_upper_bound']
                return result
            monkeypatch.setattr(runner.client, '_build_payload', oversized)
            with pytest.raises(StateStoreError, match='cannot cover'):
                runner.obtain(call)
            assert not sockets['writes'] and ledger.receipt()['attempts'][0]['charged_cost_microusd'] == original['charged_cost_microusd']
        else:
            assert json.loads(runner.obtain(call)[0]) == {'answer':'fixture'}
            assert sum(w.startswith(b'POST ') for w in sockets['writes']) == 1
            assert ledger.receipt()['attempts'][0]['reserved_cost_microusd'] == original['reserved_cost_microusd']
        assert bounds == (runner.client.billing_prompt_token_upper_bound, runner.client.billing_completion_token_upper_bound)
        assert len(ledger.receipt()['attempts']) == 1
        assert store.view().get('model_calls', call)['request_ref'] == request_ref
        assert store.verify()['verdict'] == 'passed'
