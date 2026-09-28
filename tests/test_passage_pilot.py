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
        assert len(sends)==1 and ledger.receipt()['totals']['attempted_calls']==1
