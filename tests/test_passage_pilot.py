"""The comparison harness must retain real bytes and never resend unknown calls."""
import io
import json
import hashlib
import copy

import pytest

from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.decisions import service_config, SERVICE, MODEL, BASE_URL
from edara.agent.store_v2 import StateStoreError
from edara.llm.client import LLMClient
from evaluation.passage_pilot import PilotCalls, freeze
from edara.agent.store_v2 import digest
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


def unknown_grant(root, config, ledger, name):
    """Synthetic explicit authorization; never reads real approvals or credentials."""
    saved = json.loads((root/'calls'/name/'request.json').read_bytes())
    attempt = ledger.receipt()['attempts'][-1]
    files = ['manifest.json', 'inputs.json', *(f'calls/{name}/{f}' for f in
             ('request.json', 'dispatched.json', 'transfer.json'))]
    quote = 'Fixture approval: resend only this review once, retain both costs and sources.'
    return dict(schema_version='edara.pilot-unknown-authorization/v1', root=str(root.resolve()),
        config_sha256=digest(config), scope_id=ledger.scope_id, parent_name=name, approved=True,
        max_replacements=1, preserve_unknown_cost=True, preserve_code_revision=True,
        user_quote=quote, user_quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), approval_source='fake user message',
        files={p:hashlib.sha256((root/p).read_bytes()).hexdigest() for p in files},
        reservation_id=attempt['reservation_id'], attempt_sha256=digest(attempt),
        binding_sha256=hashlib.sha256((ledger._binding_root/(attempt['reservation_id']+'.json')).read_bytes()).hexdigest(),
        replacement_cost_upper_microusd=attempt['reserved_cost_microusd'])


@pytest.mark.parametrize('retry_unknown', [False, True])
def test_explicit_unknown_replacement_preserves_cost_and_cannot_reset(tmp_path, monkeypatch, retry_unknown):
    from budget_fixture import _policy, BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
    from edara.agent.model_transport import ProviderOutputTruncated
    from edara.llm.client import LLMError
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(),
        scope_limits_microusd={'local-comparison':100000})
    config = dict(campaign=binding, network=dict(mode='strict', proxy=dict(mode='direct')))
    setting = dict(base_url=CHAT_URL, api_key_env='DEEPSEEK_API_KEY', identity=dict(model_id=CHAT_MODEL),
        parameters=dict(max_tokens=16, temperature=0, request_options={}, response_format_json=True))
    root = tmp_path/'pilot'
    freeze(root/'manifest.json', {'source':'frozen'})
    freeze(root/'inputs.json', {'input':'frozen'})
    sends = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw); self.headers = {'content-length':str(len(raw))}
    def open_live(self, request, url, trace):
        trace.begin(); trace.finish('success'); trace.before_write()
        trace.request_write_started=True; trace.stage('request_write')
        sends.append(request.data)
        if len(sends)==2 or (len(sends)==3 and retry_unknown):
            raise TimeoutError('Fixture unknown after request write')
        finish = 'length' if len(sends)==1 else 'stop'
        return Response(json.dumps(dict(model=CHAT_MODEL, choices=[dict(finish_reason=finish,
            message=dict(content='' if finish=='length' else '{"ok":true}'))],
            usage=dict(prompt_tokens=5, completion_tokens=16, total_tokens=21))).encode())
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixture-only')
    monkeypatch.setattr(LLMClient, '_open_live', open_live)
    messages = [dict(role='user', content='Same frozen review')]
    with CampaignLedger(binding, scope_id='local-comparison') as ledger:
        LLMClient.configure_budget(ledger)
        try:
            with pytest.raises(ProviderOutputTruncated):
                PilotCalls(root,config,ledger).call('review',setting,messages=messages)
            kwargs = dict(replay_from=root, completion_limits={'review':32})
            with pytest.raises(LLMError):
                PilotCalls(root,config,ledger,**kwargs).call('review',setting,messages=messages)
            name='review-output-32'
            original={p.name:p.read_bytes() for p in (root/'calls'/name).iterdir()}
            prior_attempt=copy.deepcopy(ledger.receipt()['attempts'][-1])
            grant=unknown_grant(root,config,ledger,name)
            with pytest.raises(StateStoreError):
                PilotCalls(root,config,ledger,**kwargs).call('review',setting,messages=messages)
            for key, value in [('approved',False),('max_replacements',2),('config_sha256','0'*64),
                               ('attempt_sha256','0'*64),('binding_sha256','0'*64),('user_quote','changed')]:
                bad=dict(grant,**{key:value})
                with pytest.raises(StateStoreError):
                    PilotCalls(root,config,ledger,unknown_authorization=bad,**kwargs).call('review',setting,messages=messages)
            bad=copy.deepcopy(grant); bad['files'][f'calls/{name}/transfer.json']='0'*64
            with pytest.raises(StateStoreError):
                PilotCalls(root,config,ledger,unknown_authorization=bad,**kwargs).call('review',setting,messages=messages)
            with pytest.raises(StateStoreError):
                PilotCalls(tmp_path/'other-root',config,ledger,unknown_authorization=grant,**kwargs).call('review',setting,messages=messages)
            calls=PilotCalls(root,config,ledger,unknown_authorization=grant,**kwargs)
            assert calls.resolved_name(name)==name+'-authorized-resend-1'
            with pytest.raises(StateStoreError):
                calls.call('review',setting,messages=[dict(role='user',content='Changed review')])
            assert len(sends)==2
            if retry_unknown:
                with pytest.raises(LLMError): calls.call('review',setting,messages=messages)
                with pytest.raises(StateStoreError): calls.call('review',setting,messages=messages)
            else:
                assert calls.call('review',setting,messages=messages)=={'ok':True}
                assert calls.call('review',setting,messages=messages)=={'ok':True}
                assert calls.observations[-1]['response_reused']
                assert calls.observations[-1]['unknown_replacement_of']['parent_name']==name
            assert len(sends)==3 and sends[1]==sends[2]
            assert ledger.receipt()['totals']['attempted_calls']==3
            assert ledger.receipt()['attempts'][1]==prior_attempt
            assert ledger.receipt()['totals']['charged_cost_microusd']>=prior_attempt['charged_cost_microusd']
            assert original=={p.name:p.read_bytes() for p in (root/'calls'/name).iterdir()}
            # Editing the claimed root cannot get a second campaign reservation for the unique ID.
            import shutil
            shutil.copytree(root,tmp_path/'copied')
            altered=dict(grant,root=str((tmp_path/'copied').resolve()))
            copied=PilotCalls(tmp_path/'copied',config,ledger,unknown_authorization=altered,
                              replay_from=tmp_path/'copied',completion_limits={'review':32})
            if retry_unknown:
                with pytest.raises(StateStoreError):copied.call('review',setting,messages=messages)
            else:
                # The immutable claim binds the original root, even if a caller rewrites the grant.
                with pytest.raises(StateStoreError):copied.call('review',setting,messages=messages)
            assert len(sends)==3
        finally:
            LLMClient.clear_budget()
