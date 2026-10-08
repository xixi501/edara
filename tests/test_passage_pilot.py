"""The comparison harness must retain real bytes and never resend unknown calls."""
import io
import json

import pytest

from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.decisions import service_config, SERVICE, MODEL, BASE_URL
from edara.agent.store_v2 import StateStoreError
from edara.llm.client import LLMClient
from evaluation.passage_pilot import PilotCalls
from test_agent_decisions import answer, chunks
from edara.agent.passage_decisions import payload_for


@pytest.mark.parametrize('unknown', [False, True])
def test_native_pilot_preserves_delivery_and_campaign_without_resend(tmp_path, monkeypatch, unknown):
    from budget_fixture import _policy
    setting = service_config()
    policy = _policy()
    policy['pricing'] = [dict(base_url=BASE_URL,model=MODEL,response_model_aliases=setting['response_models'],
        input_microusd_per_million_tokens=42000,output_microusd_per_million_tokens=0,
        source_checked_on='2026-09-29',source_url='https://openrouter.ai/typesafe/jev-1.13')]
    binding = create_usd_campaign(tmp_path/'campaign', policy=policy, scope_limits_microusd={'local-comparison':10000})
    config = dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')))
    sends=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):
            super().__init__(raw);self.headers={'Content-Length':str(len(raw))}
    def open_live(self, request, url, trace):
        sends.append(url); trace.begin(); trace.finish('success');trace.before_write()
        if unknown:raise TimeoutError('Injected unknown outcome')
        return Response(json.dumps(answer(json.loads(request.data))).encode())
    monkeypatch.setenv('JEV','fixture-only')
    monkeypatch.setattr(LLMClient,'_open_live',open_live)
    with CampaignLedger(binding,scope_id='local-comparison') as ledger:
        calls=PilotCalls(tmp_path/'pilot',config,ledger)
        payload=payload_for('risk',chunks(9))
        if unknown:
            with pytest.raises(TimeoutError):calls.call('native',setting,native=payload)
            with pytest.raises(StateStoreError):calls.call('native',setting,native=payload)
        else:
            first=calls.call('native',setting,native=payload)
            second=calls.call('native',setting,native=payload)
            assert first==second and calls.observations[-1]['response_reused']
            assert (tmp_path/'pilot/calls/native/delivery.json').is_file()
            retained=(tmp_path/'pilot/calls/native/delivery.json').read_bytes()
            corrected=PilotCalls(tmp_path/'reanalysis',config,ledger,replay_from=tmp_path/'pilot')
            assert corrected.call('native',setting,native=payload)==first
            assert (tmp_path/'pilot/calls/native/delivery.json').read_bytes()==retained
            assert corrected.observations[-1]['response_reused']
            chained=PilotCalls(tmp_path/'third-pass',config,ledger,replay_from=tmp_path/'reanalysis')
            assert chained.call('native',setting,native=payload)==first
            assert chained.observations[-1]['response_reused']
        assert len(sends)==1 and ledger.receipt()['totals']['attempted_calls']==1


@pytest.mark.parametrize('outcome', ['length', 'stop', 'unknown', 'fresh'])
def test_chat_replacement_requires_known_truncation_and_records_transfer(tmp_path, monkeypatch, outcome):
    from budget_fixture import _policy, BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
    from edara.agent.model_transport import ProviderOutputTruncated
    from edara.llm.client import LLMError
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(),
        scope_limits_microusd={'local-comparison':100000})
    config=dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')))
    setting=dict(base_url=CHAT_URL,api_key_env='DEEPSEEK_API_KEY',identity=dict(model_id=CHAT_MODEL),
        parameters=dict(max_tokens=16,temperature=0,request_options={},response_format_json=True))
    sends=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):
            super().__init__(raw);self.headers={'content-length':str(len(raw))}
    def open_live(self,request,url,trace):
        assert trace is not None
        trace.begin();trace.finish('success');trace.before_write()
        trace.request_write_started=True;trace.stage('request_write')
        sends.append(json.loads(request.data))
        if outcome=='unknown':raise TimeoutError('Unknown request outcome')
        finish=('stop' if outcome=='fresh' else outcome) if len(sends)==1 else 'stop'
        return Response(json.dumps(dict(model=CHAT_MODEL,choices=[dict(finish_reason=finish,
            message=dict(content='' if finish=='length' else '{"ok":true}'))],
            usage=dict(prompt_tokens=5,completion_tokens=16,total_tokens=21,
                prompt_tokens_details=dict(cached_tokens=2)))).encode())
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixture-only')
    monkeypatch.setattr(LLMClient,'_open_live',open_live)
    messages=[dict(role='user',content='Review this fixed comparison.')]
    with CampaignLedger(binding,scope_id='local-comparison') as ledger:
        LLMClient.configure_budget(ledger)
        try:
            first=PilotCalls(tmp_path/'first',config,ledger,
                completion_limits={'review':32} if outcome=='fresh' else None)
            if outcome=='length':
                with pytest.raises(ProviderOutputTruncated):first.call('review',setting,messages=messages)
            elif outcome=='unknown':
                with pytest.raises(LLMError):first.call('review',setting,messages=messages)
            else:
                assert first.call('review',setting,messages=messages)=={'ok':True}
            assert (tmp_path/'first/calls/review/dispatched.json').exists()
            diagnostic=json.loads((tmp_path/'first/calls/review/transfer.json').read_bytes())
            assert diagnostic['model_request_write_started']
            preserved={p.name:p.read_bytes() for p in (tmp_path/'first/calls/review').iterdir()}
            second=PilotCalls(tmp_path/'second',config,ledger,replay_from=tmp_path/'first',
                completion_limits={'review':32})
            if outcome=='length':
                assert second.call('review',setting,messages=messages)=={'ok':True}
                assert second.call('review',setting,messages=messages)=={'ok':True}
                assert len(sends)==2 and sends[1]['max_tokens']==32
                assert second.observations[-1]['response_reused']
                assert second.observations[-1]['replacement_of']['reason']=='provider_output_truncated'
                assert second.observations[-1]['caches']['provider']==2
                assert second.observations[-1]['timing']['network_seconds'] is not None
                third=PilotCalls(tmp_path/'third',config,ledger,replay_from=tmp_path/'second',
                    completion_limits={'review':32})
                assert third.call('review',setting,messages=messages)=={'ok':True}
                assert third.observations[-1]['response_reused'] and len(sends)==2
            elif outcome=='fresh':
                assert second.call('review',setting,messages=messages)=={'ok':True}
                assert second.observations[-1]['response_reused'] and len(sends)==1
            else:
                with pytest.raises(StateStoreError):second.call('review',setting,messages=messages)
                assert len(sends)==1
            assert preserved=={p.name:p.read_bytes() for p in (tmp_path/'first/calls/review').iterdir()}
            assert ledger.receipt()['totals']['attempted_calls']==len(sends)
        finally:
            LLMClient.clear_budget()
