"""Explicit external support snapshot checks; no real run, model or Docker access."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from edara.agent.store_v2 import StateStoreError
from evaluation.passage_pilot import freeze


@pytest.fixture
def support():
    location = os.environ.get('EDARA_M3_AUTHORIZED_SUPPORT')
    if not location:
        pytest.skip('An explicitly frozen external support snapshot was not selected.')
    path = Path(location)/'evaluation/preparation_workspace_pilot.py'
    spec = importlib.util.spec_from_file_location('unknown_support_fixture', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_support_admission_and_unknown_guard_use_same_new_identity(tmp_path, monkeypatch, support):
    from budget_fixture import _policy, BASE_URL, MODEL
    root=tmp_path/'pilot'
    base='case-review'; parent=base+'-output-32'
    freeze(root/'calls'/base/'delivery.json', {})
    freeze(root/'calls'/parent/'request.json', {})
    setting=dict(base_url=BASE_URL,identity=dict(model_id=MODEL),parameters=dict(
        max_tokens=16,temperature=0,request_options={},response_format_json=True))
    calls=SimpleNamespace(root=root,completion_limits={base:32},known_truncation_from={},
        config=dict(roles=dict(proposer=setting,scientific_reviewer=setting)),
        ledger=SimpleNamespace(receipt=lambda:dict(policy=_policy())),
        authorized_unknown=lambda name:{} if name==parent else None,
        resolved_name=lambda name:name+'-authorized-resend-1' if name==parent else name)
    admitted=[]
    monkeypatch.setattr(support,'_admit',lambda plans,ledger,root:admitted.extend(plans))
    bounds=support.budget_pair(calls,'case',dict(system='fixed',prompt='full'),None,None,None)
    assert set(bounds)=={'case-generate','case-review'}
    assert admitted[-1]['name']==parent+'-authorized-resend-1'
    assert admitted[-1]['output_token_limit']==32
    assert admitted[-1]['cost_microusd']>0
    assert support.completion_output(calls,base,setting)==32
    # The sole exception covers only the original unknown, never the replacement.
    freeze(root/'calls'/(parent+'-authorized-resend-1')/'request.json',{})
    with pytest.raises(StateStoreError,match='unknown outcome'):
        support.completion_output(calls,base,setting)


def test_support_continuation_preserves_initial_manifest_and_binds_authorization(tmp_path,support):
    from edara.agent.store_v2 import digest
    base='m3-stdlib-r1-review'
    current=dict(pilot_sha256='old',input_sha256='input',config_sha256='config',package_sources={'a':'a'},scope='fixed')
    support.capture_manifest(tmp_path,current,{})
    original=(tmp_path/'manifest.json').read_bytes()
    freeze(tmp_path/'calls'/base/'request.json',{})
    freeze(tmp_path/'calls'/base/'delivery.json',{})
    grant=dict(frozen='permission')
    support.capture_manifest(tmp_path,dict(current,pilot_sha256='support'),{base:16384},grant)
    import json
    continuation=json.loads(next((tmp_path/'continuations').glob('*.json')).read_bytes())
    assert continuation['unknown_authorization_sha256']==digest(grant)
    assert (tmp_path/'manifest.json').read_bytes()==original
    with pytest.raises(StateStoreError,match='inputs, configuration'):
        support.capture_manifest(tmp_path,dict(current,input_sha256='changed'),{base:16384},grant)


@pytest.mark.parametrize('final_unknown',[False,True])
def test_known_child_growth_keeps_both_lineage_layers_and_never_retries_unknown(tmp_path,monkeypatch,final_unknown):
    import base64
    import copy
    import io
    import json
    from budget_fixture import _policy, BASE_URL, MODEL
    from edara.agent.campaign_budget import CampaignLedger,create_usd_campaign
    from edara.agent.decisions import UTF8_ENCODING
    from edara.agent.model_transport import ProviderOutputTruncated
    from edara.agent.store_v2 import digest
    from edara.llm.client import LLMClient,LLMError
    from test_passage_pilot import unknown_grant
    location=os.environ.get('EDARA_M3_AUTHORIZED_SUPPORT')
    if not location:pytest.skip('Explicit support snapshot not selected.')
    spec=importlib.util.spec_from_file_location('known_growth_fixture',Path(location)/'evaluation/passage_pilot.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    if not hasattr(m.PilotCalls,'known_output_parent'):pytest.skip('Known child continuation is a v2 support feature.')
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(),scope_limits_microusd={'local-comparison':100000})
    setting=dict(base_url=BASE_URL,api_key_env='DEEPSEEK_API_KEY',identity=dict(model_id=MODEL),
        parameters=dict(max_tokens=16,temperature=0,request_options={},response_format_json=True))
    config=dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')),
                roles=dict(scientific_reviewer=setting,proposer=setting))
    root=tmp_path/'pilot';freeze(root/'manifest.json',{});freeze(root/'inputs.json',{})
    sent=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):super().__init__(raw);self.headers={'content-length':str(len(raw))}
    def live(self,request,url,trace):
        trace.begin();trace.finish('success');trace.before_write();trace.request_write_started=True;trace.stage('request_write')
        sent.append(request.data)
        if len(sent)==2 or (len(sent)==4 and final_unknown):raise TimeoutError('Injected unknown')
        finish='length' if len(sent) in (1,3) else 'stop'
        return Response(json.dumps(dict(model=MODEL,choices=[dict(finish_reason=finish,message=dict(content='' if finish=='length' else '{"ok":true}'))],
            usage=dict(prompt_tokens=5,completion_tokens=16,total_tokens=21))).encode())
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixture-only');monkeypatch.setattr(LLMClient,'_open_live',live)
    messages=[dict(role='user',content='Frozen full review')]
    with CampaignLedger(binding,scope_id='local-comparison') as ledger:
        LLMClient.configure_budget(ledger)
        try:
            common=dict(replay_from=root,canonical_chat=True,native_encoding=UTF8_ENCODING)
            with pytest.raises(ProviderOutputTruncated):m.PilotCalls(root,config,ledger).call('review',setting,messages=messages)
            with pytest.raises(LLMError):m.PilotCalls(root,config,ledger,completion_limits={'review':32},**common).call('review',setting,messages=messages)
            parent='review-output-32';grant=unknown_grant(root,config,ledger,parent)
            with pytest.raises(ProviderOutputTruncated):m.PilotCalls(root,config,ledger,completion_limits={'review':32},unknown_authorization=grant,**common).call('review',setting,messages=messages)
            child=parent+'-authorized-resend-1';child_root=root/'calls'/child
            original={str(p.relative_to(root)):p.read_bytes() for p in (root/'calls').rglob('*') if p.is_file()}
            old_attempts=copy.deepcopy(ledger.receipt()['attempts'])
            params=dict(completion_limits={'review':64},unknown_authorization=grant,known_truncation_from={'review':child},**common)
            calls=m.PilotCalls(root,config,ledger,**params)
            child_request=json.loads((child_root/'request.json').read_bytes())
            assert 'replacement_of' in child_request and 'unknown_replacement_of' in child_request
            assert calls.known_output_parent('review')==child_request
            # Every source field and the confirmed delivery must pass before another network send.
            for mutation in ('identity','usage','stop','unknown','binding','lineage'):
                file=child_root/('request.json' if mutation=='lineage' else 'delivery.json')
                raw=file.read_bytes();value=json.loads(raw)
                if mutation=='unknown':file.unlink()
                elif mutation=='lineage':
                    value.pop('replacement_of');file.write_text(json.dumps(value))
                else:
                    body=json.loads(base64.b64decode(value['provider_response_base64']))
                    if mutation=='identity':body['model']='wrong'
                    if mutation=='usage':body.pop('usage')
                    if mutation=='stop':body['choices'][0]['finish_reason']='stop'
                    if mutation=='binding':value['budget_attempt']['reservation_id']='call-0001'
                    value['provider_response_base64']=base64.b64encode(json.dumps(body).encode()).decode();file.write_text(json.dumps(value))
                with pytest.raises(StateStoreError):calls.known_output_parent('review')
                file.write_bytes(raw)
            with pytest.raises(StateStoreError):calls.call('review',setting,messages=[dict(role='user',content='changed')])
            with pytest.raises(StateStoreError):m.PilotCalls(root,config,ledger,**dict(params,completion_limits={'review':32769})).call('review',setting,messages=messages)
            assert len(sent)==3
            if final_unknown:
                with pytest.raises(LLMError):calls.call('review',setting,messages=messages)
                with pytest.raises(StateStoreError):calls.call('review',setting,messages=messages)
            else:
                assert calls.call('review',setting,messages=messages)=={'ok':True}
                assert calls.call('review',setting,messages=messages)=={'ok':True}
                assert calls.observations[-1]['response_reused']
            assert len(sent)==4 and ledger.receipt()['attempts'][:3]==old_attempts
            assert not calls.unknown_authorization_used and calls.known_truncation_uses=={'review'}
            new=json.loads((root/'calls'/(child+'-output-64')/'request.json').read_bytes())
            assert new['replacement_of']['reason']=='provider_output_truncated'
            assert new['replacement_of']['request_sha256']==digest(child_request)
            assert new['replacement_of']['source']==str(child_root)
            assert 'unknown_replacement_of' not in new
            assert all((root/p).read_bytes()==data for p,data in original.items())
        finally:LLMClient.clear_budget()


def test_exact_review_tail_repair_reuses_response_and_rejects_other_content(tmp_path,monkeypatch):
    import hashlib
    import io
    import json
    from budget_fixture import _policy,BASE_URL,MODEL
    from edara.agent.campaign_budget import CampaignLedger,create_usd_campaign
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.store_v2 import digest
    from edara.llm.client import LLMClient
    location=os.environ.get('EDARA_M3_AUTHORIZED_SUPPORT')
    if not location:pytest.skip('Explicit format support snapshot not selected.')
    spec=importlib.util.spec_from_file_location('tail_repair_fixture',Path(location)/'evaluation/passage_pilot.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    if not hasattr(m,'offline_review_content'):pytest.skip('Exact review tail repair belongs to a separate format support snapshot.')
    h=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    text='\n{"approved": true, "issues": []}\n``'
    setting=dict(base_url=BASE_URL,api_key_env='DEEPSEEK_API_KEY',identity=dict(model_id=MODEL),
        parameters=dict(max_tokens=32,temperature=0,request_options={},response_format_json=True))
    binding=create_usd_campaign(tmp_path/'campaign',policy=_policy(),scope_limits_microusd={'local-comparison':100000})
    config=dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')))
    root=tmp_path/'pilot';freeze(root/'manifest.json',{});freeze(root/'inputs.json',{})
    sends=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):super().__init__(raw);self.headers={'content-length':str(len(raw))}
    def live(self,request,url,trace):
        trace.begin();trace.finish('success');trace.before_write();trace.request_write_started=True;trace.stage('request_write');sends.append(request.data)
        return Response(json.dumps(dict(model=MODEL,choices=[dict(finish_reason='stop',message=dict(content=text))],usage=dict(prompt_tokens=5,completion_tokens=16,total_tokens=21))).encode())
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixture-only');monkeypatch.setattr(LLMClient,'_open_live',live)
    messages=[dict(role='user',content='Review fixed complete source')]
    with CampaignLedger(binding,scope_id='local-comparison') as ledger:
        LLMClient.configure_budget(ledger)
        try:
            with pytest.raises(json.JSONDecodeError):m.PilotCalls(root,config,ledger).call('review',setting,messages=messages)
            directory=root/'calls/review';request=json.loads((directory/'request.json').read_bytes())
            original={p.name:p.read_bytes() for p in directory.iterdir()}
            before=ledger.receipt()
            grant=dict(schema_version='edara.pilot-review-tail-repair/v1',root=str(root.resolve()),name='review',
                config_sha256=digest(config),request_file_sha256=h(directory/'request.json'),request_digest=digest(request),
                delivery_file_sha256=h(directory/'delivery.json'),original_content_sha256=hashlib.sha256(text.encode()).hexdigest(),
                canonical_content_sha256=hashlib.sha256(canonical_json_bytes(dict(approved=True,issues=[]))).hexdigest(),
                manifest_sha256=h(root/'manifest.json'),inputs_sha256=h(root/'inputs.json'),transformation='remove_exact_terminal_two_backticks')
            for field in ('request_file_sha256','delivery_file_sha256','request_digest','original_content_sha256','canonical_content_sha256','manifest_sha256','inputs_sha256'):
                with pytest.raises(StateStoreError):
                    m.offline_review_content(root,config,'review',request,directory/'delivery.json',text,dict(grant,**{field:'0'*64}),'stop')
            for bad_text in (text+'extra','{"approved":true,"issues":[]} trailing\n``','{"approved":true,"issues":[]} {}\n``','{"approved":false,"issues":[]}\n``','{"approved":true,"issues":[]}\n```'):
                altered=dict(grant,original_content_sha256=hashlib.sha256(bad_text.encode()).hexdigest())
                with pytest.raises((StateStoreError,json.JSONDecodeError)):
                    m.offline_review_content(root,config,'review',request,directory/'delivery.json',bad_text,altered,'stop')
            with pytest.raises(StateStoreError):m.offline_review_content(root,config,'review',request,directory/'delivery.json',text,grant,'length')
            calls=m.PilotCalls(root,config,ledger,replay_only=True,content_recovery=grant)
            assert calls.call('review',setting,messages=messages)==dict(approved=True,issues=[])
            assert calls.call('review',setting,messages=messages)==dict(approved=True,issues=[])
            assert calls.observations[-1]['response_reused'] and len(sends)==1
            assert ledger.receipt()==before
            assert all((directory/n).read_bytes()==data for n,data in original.items())
            repairs=list((root/'content-repairs').glob('*.json'));assert len(repairs)==1
            repaired=json.loads(repairs[0].read_bytes())
            assert repaired['original_text']==text and repaired['repaired_text']==text[:-2]
            assert repaired['finish_reason']=='stop' and repaired['new_model_dispatches']==0
        finally:LLMClient.clear_budget()
