import io
import json
from copy import deepcopy
import pytest
import evidence_fixture as f
from test_agent_decisions import native_fixture, answer
from test_evidence_pair_ranking import fixture
from edara.agent import evidence_pair_evaluation as ev, evaluation_closure as closure
from edara.agent.evidence_pair_ranking import select
from edara.agent.store_v2 import StateStoreError, StateUpdate, AgentStateStoreV2
from edara.agent.run_control import control_batch
from edara.agent.connection_recovery import ConnectionRecovery, connection_status
from edara.agent.cooperative_pause import PauseRequested
from edara.agent.model_recovery import active_calls
from edara.llm.client import LLMClient


@pytest.mark.parametrize('pending', ['unsent', 'dispatched', 'received'])
def test_close_preserves_history_and_rejects_sent_work(tmp_path, monkeypatch, pending):
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, *ev.CODECS, *closure.CODECS))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'pair_evaluation':ev.validate_transition, 'closure':closure.validate_transition})
    store, _, _, scorer = native_fixture(tmp_path)
    try:
        store.commit(store.head(), control_batch(store,status='running',reason_code='initialized',created_at=f.NOW))
        store.commit(store.head(), control_batch(store,status='paused',reason_code='user_paused',created_at=f.NOW))
        a=fixture(4); b=deepcopy(a); b['context_id']='second-context'
        chosen=select(a,{s['artifact_sha256']:3 for s in a['statements']})
        missed=next(s['artifact_sha256'] for s in a['statements'] if s['artifact_sha256'] not in chosen)
        protocol=dict(schema_version=ev.PROTOCOL,state_ref=store.head().as_dict(),ranking=ev.build_plan([a,b],ev.service_config()),
            known_labels={a['context_id']:[dict(status='accepted',statement_sha256=missed)],b['context_id']:[]},
            audit_order={c['context_id']:sorted(s['artifact_sha256'] for s in c['statements']) for c in (a,b)},audit_per_context=3,required_known_accepted=1)
        monkeypatch.setattr(ev,'capture_protocol',lambda view:deepcopy(protocol))
        monkeypatch.setattr(ev,'preview',lambda view,p:dict(admitted=True,review_upper=[]))
        key=ev.authorize(store,protocol,reason='test full frozen pool',created_at=f.NOW)
        sent=[]
        class Response(io.BytesIO):
            status=200
            def __init__(self,raw):super().__init__(raw);self.headers={'Content-Length':str(len(raw))}
        def send(request,url,trace):
            trace.recovery.before_attempt();trace.begin();trace.finish('success');trace.recovery.finish('success')
            trace.before_write();trace.request_write_started=True
            payload=json.loads(request.data);sent.append(payload)
            if len(sent)>1 and pending=='dispatched':raise TimeoutError('unknown outcome')
            return Response(json.dumps(answer(payload)).encode())
        monkeypatch.setattr(scorer.client,'_open_live',send)
        plan=ev.score_plan(protocol,0);scorer.bind_execution(plan['invocation_id']);scorer.call(plan,0)
        call_id=scorer.call_ids[-1];call=scorer.journal.record(call_id)
        row=dict(schema_version=ev.RESULT_SCHEMA,evaluation_id=key,kind='score',index=0,call_id=call_id,value=ev.decode_call(store.view(),call,'score',0))
        ref=store.put_object('pair_evaluation_result',row)
        scorer.journal.commit_science(call_id,[StateUpdate(ev.RESULTS,ev.result_key(key,'score',0),ref)])
        plan=ev.score_plan(protocol,1);scorer.bind_execution(plan['invocation_id'])
        if pending=='unsent':
            def no_send(call_id,request):
                recovery=ConnectionRecovery(store,call_id)
                recovery.reserve(scorer.ledger,base_url=scorer.setting['base_url'],model=scorer.identity['model_id'],
                    input_token_upper_bound=scorer.setting['limits']['request_input_token_bound'],output_token_limit=request['output_token_bound'])
                raise PauseRequested('pause before any network attempt')
            monkeypatch.setattr(scorer,'_send',no_send)
            with pytest.raises(PauseRequested):scorer.call(plan,0)
        elif pending=='dispatched':
            with pytest.raises(TimeoutError):scorer.call(plan,0)
        else:scorer.call(plan,0)
        before=dict(store.view().references('model_calls'));receipt=deepcopy(scorer.ledger.receipt())
        if pending!='unsent':
            with pytest.raises(StateStoreError,match='proven unsent'):
                closure.close(store,key,expected_state_ref=store.head().as_dict(),reason='failed quality',created_at=f.NOW)
            assert dict(store.view().references('model_calls'))==before
            return
        result=closure.close(store,key,expected_state_ref=store.head().as_dict(),reason='failed quality',created_at=f.NOW)
        excluded=closure.excluded_calls(store.view());assert len(excluded)==1
        assert dict(store.view().references('model_calls'))==before
        assert scorer.ledger.receipt()==receipt
        assert connection_status(store.view())==[]
        assert all(c['phase']=='committed' for _,c in active_calls(store.view()))
        assert ev.replay(store.view(),key)['status']=='closed_quality_failed'
        with pytest.raises(StateStoreError,match='closed'):ev.execute(store,protocol,reason='cannot restart')
        assert closure.close(store,key,expected_state_ref=store.head().as_dict(),reason='duplicate close',created_at=f.NOW)==result
        codecs=tuple(store._codecs.values());validators=dict(store._validators);store.close()
        store=AgentStateStoreV2.open(tmp_path,codecs=codecs,validators=validators,writable=True)
        assert closure.excluded_calls(store.view())==excluded
        assert dict(store.view().references('model_calls'))==before
        assert store.verify()['verdict']=='passed'
    finally:
        LLMClient.clear_budget();store.close()
