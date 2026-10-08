from copy import deepcopy
import pytest
import test_agent_model_recovery as m
from edara.agent import work_continuation as work, model_recovery as recovery
from edara.agent.campaign_budget import create_usd_campaign
from edara.agent.store_v2 import AgentStateStoreV2, StateStoreError
from edara.agent.run_control import control_batch, control_config
from edara.agent.call_journal import CallOutcomeUnknown
from edara.errors import LLMError
from edara.llm.client import LLMClient


def setup(tmp_path,monkeypatch):
    policy=m.c.model._policy()
    binding=create_usd_campaign(tmp_path/'campaign',policy=policy,scope_limits_microusd={})
    monkeypatch.setattr(m.c,'CODECS',(*m.c.CODECS,*work.CODECS))
    monkeypatch.setattr(m.c,'VALIDATORS',m.c.VALIDATORS|{'work':work.validate_transition})
    return m.setup(tmp_path/'run',monkeypatch,extra_config={'campaign':binding,'model_call_recovery':recovery.AUTOMATIC_POLICY},call_limit=10)


def reopen(store,tmp_path):
    codecs=tuple(store._codecs.values());validators=dict(store._validators);store.close()
    return AgentStateStoreV2.open(tmp_path/'run',codecs=codecs,validators=validators,writable=True)


def test_work_extension_preserves_usage_reopen_and_money_ceiling(tmp_path,monkeypatch):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    try:
        store.commit(store.head(),control_batch(store,status='paused',reason_code='user_paused',created_at=m.c.NOW))
        before=control_config(store.view())['limits'];calls=dict(store.view().references('model_calls'))
        task=dict(description='Next source-bound acquisition segment',source_refs=[store.view().reference('model_calls',call).as_dict()],
                  required=dict(steps=1,executor_calls=1,network_requests=before['max_network_requests']+1,download_bytes=0),cost_upper_microusd=1)
        bad=deepcopy(task);bad['cost_upper_microusd']=10**15
        with pytest.raises(StateStoreError,match='campaign money'):work.preview(store.view(),bad)
        plan=work.preview(store.view(),task)
        row=work.apply(store,plan,reason='explicit automatic continuation authority',created_at=m.c.NOW)
        assert control_config(store.view())['limits']['max_network_requests']==before['max_network_requests']+1
        assert dict(store.view().references('model_calls'))==calls
        with pytest.raises(StateStoreError,match='exact paused'):work.apply(store,plan,reason='stale',created_at=m.c.NOW)
        store=reopen(store,tmp_path)
        assert control_config(store.view())['limits']==row['after']
        assert dict(store.view().references('model_calls'))==calls
        assert store.verify()['verdict']=='passed'
    finally:LLMClient.clear_budget();store.close()


def test_exhausted_recovery_extends_one_request_without_reset(tmp_path,monkeypatch):
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    m.c.sockets(monkeypatch,'body')
    try:
        current=call
        for i in range(2):
            current=m.interrupt_and_replace(store,ledger,current,now)
        with pytest.raises(LLMError):m.c.transport(store,ledger).obtain(current)
        with pytest.raises(CallOutcomeUnknown,match='exhausted'):
            recovery.recover_unknown_dispatch(store,current,reason='old allowance exhausted')
        store.commit(store.head(),control_batch(store,status='paused',reason_code='user_paused',created_at=m.c.NOW))
        before=dict(store.view().references('model_calls'));receipt=deepcopy(ledger.receipt())
        row=work.extend_recovery(store,current,expected_state_ref=store.head().as_dict(),reason='diagnosed transport fault; authorized next replacement',created_at=m.c.NOW)
        assert row['replacement_index']==3
        store=reopen(store,tmp_path)
        replacement=recovery.recover_unknown_dispatch(store,current,reason='use prospective extension')
        record=store.view().get('model_calls',replacement)
        assert record['retry']['index']==3 and replacement!=current
        for key,ref in before.items():assert store.view().reference('model_calls',key)==ref
        assert ledger.receipt()==receipt
        assert record['request_ref']==store.view().get('model_calls',call)['request_ref']
        assert work.recovery_delay(store.view(),record,4) is None
        assert store.verify()['verdict']=='passed'
    finally:LLMClient.clear_budget();store.close()
