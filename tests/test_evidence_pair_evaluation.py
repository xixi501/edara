import io
import json
from copy import deepcopy
import pytest
from edara.agent import evidence_pair_evaluation as ev
from edara.agent.store_v2 import StateStoreError, StateUpdate, ObjectRef, digest
from test_agent_decisions import native_fixture, answer
from test_evidence_pair_ranking import fixture


@pytest.mark.parametrize('unknown', [False, True])
def test_paused_bound_request_billing_and_no_resend(tmp_path, monkeypatch, unknown):
    import evidence_fixture as f
    from edara.agent.run_control import control_batch
    from edara.llm.client import LLMClient
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, *ev.CODECS))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'pair_evaluation': ev.validate_transition})
    store, _, _, scorer = native_fixture(tmp_path)
    try:
        store.commit(store.head(), control_batch(store, status='running', reason_code='initialized', created_at=f.NOW))
        store.commit(store.head(), control_batch(store, status='paused', reason_code='user_paused', created_at=f.NOW))
        context=fixture(4)
        protocol=dict(schema_version=ev.PROTOCOL,state_ref=store.head().as_dict(),ranking=ev.build_plan([context],ev.service_config()),
            known_labels={context['context_id']:[]},audit_order={context['context_id']:sorted(s['artifact_sha256'] for s in context['statements'])},audit_per_context=3,required_known_accepted=0)
        monkeypatch.setattr(ev,'capture_protocol',lambda view: deepcopy(protocol))
        monkeypatch.setattr(ev,'preview',lambda view,p:dict(admitted=True,review_upper=[]))
        plan=ev.score_plan(protocol,0);scorer.bind_execution(plan['invocation_id'])
        with pytest.raises(StateStoreError,match='authorization'):
            scorer.call(plan,0)
        assert scorer.ledger.receipt()['totals']['attempted_calls']==0
        key=ev.authorize(store,protocol,reason='explicit test comparison',created_at=f.NOW)
        sent=[]
        class Response(io.BytesIO):
            status=200
            def __init__(self,raw):
                super().__init__(raw);self.headers={'Content-Length':str(len(raw))}
        def open_live(request,url,trace):
            trace.recovery.before_attempt();trace.begin();trace.finish('success');trace.recovery.finish('success')
            trace.before_write();trace.request_write_started=True
            value=json.loads(request.data);sent.append(value)
            if unknown:raise TimeoutError('unknown test send')
            return Response(json.dumps(answer(value)).encode())
        monkeypatch.setattr(scorer.client,'_open_live',open_live)
        if unknown:
            from edara.agent.call_journal import CallOutcomeUnknown
            with pytest.raises(TimeoutError):scorer.call(plan,0)
            with pytest.raises(CallOutcomeUnknown):scorer.call(plan,0)
            assert len(sent)==1
        else:
            scorer.call(plan,0)
            call_id=scorer.call_ids[-1];call=scorer.journal.record(call_id)
            assert call['phase']=='received'
            scorer.call(plan,0)
            assert len(sent)==1
            with pytest.raises(StateStoreError,match='batch differs'):
                ev.decode_call(store.view(),call,'score',1)
            row=dict(schema_version=ev.RESULT_SCHEMA,evaluation_id=key,kind='score',index=0,call_id=call_id,value=ev.decode_call(store.view(),call,'score',0))
            ref=store.put_object('pair_evaluation_result',row)
            scorer.journal.commit_science(call_id,[StateUpdate(ev.RESULTS,ev.result_key(key,'score',0),ref)])
            assert scorer.journal.record(call_id)['phase']=='committed'
            assert ev.executor_usage(store.view())==1
        assert store.view().get('run_control','current')['status']=='paused'
        assert scorer.ledger.receipt()['totals']['attempted_calls']==1
    finally:
        LLMClient._budget_ledger=None;store.close()


def test_scope_amendment_keeps_original_total_and_checks_chain(tmp_path):
    manifest={'scope_limits_microusd':{'local-comparison':1000000},'policy':{'max_cost_microusd':20000000}}
    binding={'directory':str(tmp_path),'bucket':'research','manifest_sha256':'a'*64}
    folder=tmp_path/'scope-limit-amendments';folder.mkdir()
    row=dict(schema_version='edara.campaign-scope-limit-amendment/v1',binding=binding,previous_sha256=None,
        scope_id='local-comparison',before=1000000,after=1600000,reason='user authorized',created_at='2026-10-05T00:00:00Z')
    path=folder/'000001.json';path.write_text(json.dumps(row))
    assert ev.scope_limits(tmp_path,manifest,binding)['local-comparison']==1600000
    assert manifest['policy']['max_cost_microusd']==20000000
    assert manifest['scope_limits_microusd']['local-comparison']==1000000
    row['after']=20000001;path.write_text(json.dumps(row))
    with pytest.raises(StateStoreError,match='amendment'):ev.scope_limits(tmp_path,manifest,binding)
