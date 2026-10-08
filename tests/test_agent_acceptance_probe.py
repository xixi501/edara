import json
import pytest
from decimal import Decimal
from evaluation.acceptance_probe import probe
from test_agent_campaign_budget import campaign
from edara.llm.client import LLMClient


@pytest.mark.parametrize('streaming', [False, True])
def test_priced_probe_captures_and_reuses_raw_response(tmp_path,monkeypatch,streaming):
    binding=dict(campaign(tmp_path/'campaign'),bucket='research')
    calls=[]
    class Response:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def read(self):
            if streaming:
                event = dict(model='deepseek-v4-flash',usage=dict(prompt_tokens=30,completion_tokens=6,total_tokens=36),
                    choices=[{'delta':{'content':'{"probe":"ok"}'},'finish_reason':'stop'}])
                return b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'
            return json.dumps(dict(model='deepseek-v4-flash',usage=dict(prompt_tokens=30,completion_tokens=6,total_tokens=36),
                choices=[{'message':{'content':'{"probe":"ok"}'}}])).encode()
    def request(*args):
        calls.append(1)
        return Response()
    monkeypatch.setattr(LLMClient,'_open_live',request)
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-not-a-secret')
    kwargs=dict(directory=tmp_path/'probe',campaign=binding,model='deepseek-v4-flash',
        base_url='https://api.deepseek.com',api_key_env='DEEPSEEK_API_KEY',parameters=dict(
            max_tokens=8192,temperature=1,json_mode=True,request_options={'stream':True} if streaming else {},response_format_json=True))
    result=probe(**kwargs)
    assert result['status']=='passed',result
    assert Decimal(result['budget']['cny_upper_bound']['confirmed'])>0
    assert probe(**kwargs)==result
    assert len(calls)==1
    assert (tmp_path/'probe'/'response.bin').is_file()


def test_unknown_probe_is_not_resent_or_reset(tmp_path,monkeypatch):
    binding=dict(campaign(tmp_path/'campaign'),bucket='research')
    calls=[]
    def fail(*args):
        calls.append(1)
        raise TimeoutError('synthetic timeout')
    monkeypatch.setattr(LLMClient,'_open_live',fail)
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-not-a-secret')
    kwargs=dict(directory=tmp_path/'probe',campaign=binding,model='deepseek-v4-flash',
        base_url='https://api.deepseek.com',api_key_env='DEEPSEEK_API_KEY',parameters=dict(
            max_tokens=8192,temperature=1,json_mode=True,request_options={},response_format_json=True))
    first=probe(**kwargs)
    second=probe(**kwargs)
    assert first['status']==second['status']=='failed'
    assert second['reason_code']=='request_already_reserved'
    assert first['budget']['remaining_cny']==second['budget']['remaining_cny']
    assert len(calls)==1


from evaluation.acceptance_probe import diagnostic_probe
from test_provider_delivery_diagnostics import stream
from edara.agent.store_v2 import StateStoreError


def diagnostic_kwargs(tmp_path):
    return dict(directory=tmp_path/'diagnostic',campaign=dict(campaign(tmp_path/'campaign'),bucket='research'),
        model='deepseek-v4-flash',base_url='https://api.deepseek.com',api_key_env='DEEPSEEK_API_KEY',
        parameters=dict(max_tokens=8192,temperature=1,json_mode=True,request_options={'stream':True},
                        response_format_json=True),input_bound=4096,timeout=180)


def fake_diagnostic_http(monkeypatch, raw, calls, *, timeout=False):
    class Response:
        status = 200
        headers = {}
        length = None
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def read1(self, size):
            if getattr(self,'read_once',False):
                if timeout: raise TimeoutError('private error text is never serialized')
                return b''
            self.read_once=True
            return raw
    def request(self,req,*args):
        calls.append(json.loads(req.data))
        return Response()
    monkeypatch.setattr(LLMClient,'_open_live',request)
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-not-a-secret')


def diagnostic_stream(**kwargs):
    return stream(**kwargs).replace(b'fixture-model',b'deepseek-v4-flash')


def test_diagnostic_empty_final_is_priced_preserved_and_not_resent(tmp_path,monkeypatch):
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    fake_diagnostic_http(monkeypatch,diagnostic_stream(reasoning='thinking',omit_finish=True),calls)
    first=diagnostic_probe(**kwargs)
    assert first['status']=='failed' and first['reason_code']=='final_missing'
    assert first['settled_attempt']['status']=='completed'
    assert first['delivery_diagnostic']['generation_status']=='unknown'
    assert first['delivery_diagnostic']['task_validation']=='not_available'
    assert diagnostic_probe(**kwargs)==first and len(calls)==1
    request=json.loads((kwargs['directory']/'request.json').read_bytes())
    assert request['timeout_seconds']==180 and request['input_token_bound']==4096 and request['json_mode'] is True
    with pytest.raises(StateStoreError,match='frozen request'):
        diagnostic_probe(**(kwargs|{'timeout':181}))
    assert len(calls)==1


def test_diagnostic_timeout_retains_partial_bytes_and_unknown_fee(tmp_path,monkeypatch):
    import base64
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    raw=diagnostic_stream(reasoning='partial',omit_finish=True,done=False)
    fake_diagnostic_http(monkeypatch,raw,calls,timeout=True)
    first=diagnostic_probe(**kwargs)
    assert first['status']=='failed' and first['settled_attempt']['status']=='billing_uncertain'
    assert first['delivery_diagnostic']['transport_status']=='interrupted'
    captured=json.loads((kwargs['directory']/'transfer.json').read_bytes())
    assert base64.b64decode(captured['partial_response_base64'])==raw
    assert 'private error text' not in json.dumps(captured)
    second=diagnostic_probe(**kwargs)
    assert len(calls)==1 and second['settled_attempt']==first['settled_attempt']
    assert second['reason_code']=='request_already_reserved'


def test_diagnostic_uses_json_mode_and_custom_formal_validator(tmp_path,monkeypatch):
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    kwargs['parameters']['json_mode']=False
    fake_diagnostic_http(monkeypatch,diagnostic_stream(content='OK'),calls)
    def validate(content):
        assert content=='OK'
        return {'verified':'OK'}
    kwargs.update(messages=[{'role':'user','content':'Reply OK'}],validate_content=validate,validator_id='exact-OK/v1')
    result=diagnostic_probe(**kwargs)
    assert result['status']=='passed' and result['validated_output']=={'verified':'OK'}
    assert 'response_format' not in calls[0]
    assert result['delivery_diagnostic']['task_validation']=='passed'
    assert diagnostic_probe(**kwargs)==result and len(calls)==1


@pytest.mark.parametrize('response_model,passed',[('model-alias',True),('MODEL-ALIAS',False)])
def test_diagnostic_accepts_only_priced_exact_aliases(tmp_path,monkeypatch,response_model,passed):
    from edara.agent.campaign_budget import create_usd_campaign
    from budget_fixture import _policy, BASE_URL, MODEL
    policy=_policy(); policy['pricing'][0]['response_model_aliases']=[MODEL,'model-alias']
    binding=create_usd_campaign(tmp_path/'usd',policy=policy,scope_limits_microusd={})
    calls=[]
    raw=stream(content='{"probe":"ok"}').replace(b'fixture-model',response_model.encode())
    fake_diagnostic_http(monkeypatch,raw,calls)
    kwargs=dict(directory=tmp_path/'diagnostic',campaign=binding,model=MODEL,base_url=BASE_URL,
        api_key_env='DEEPSEEK_API_KEY',parameters=dict(max_tokens=8192,temperature=1,json_mode=True,
        request_options={'stream':True},response_format_json=True))
    first=diagnostic_probe(**kwargs)
    assert (first['status']=='passed') is passed
    assert first['response_model']==response_model
    assert first['settled_attempt']['status']==('completed' if passed else 'billing_uncertain')
    second=diagnostic_probe(**kwargs)
    assert len(calls)==1 and second['settled_attempt']==first['settled_attempt']


def test_diagnostic_malformed_sse_is_saved_and_ledger_not_reset(tmp_path,monkeypatch):
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    raw=b'data: invalid json\n\ndata: [DONE]\n\n'
    fake_diagnostic_http(monkeypatch,raw,calls)
    first=diagnostic_probe(**kwargs)
    assert first['status']=='failed' and first['settled_attempt']['status']=='billing_uncertain'
    assert 'invalid_event_json' in first['delivery_diagnostic']['anomalies']
    assert (kwargs['directory']/'response.bin').read_bytes()==raw
    second=diagnostic_probe(**kwargs)
    assert len(calls)==1 and second['settled_attempt']==first['settled_attempt']



def test_diagnostic_replay_checks_transfer_binding_without_resend(tmp_path,monkeypatch):
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    fake_diagnostic_http(monkeypatch,diagnostic_stream(content='{"probe":"ok"}'),calls)
    assert diagnostic_probe(**kwargs)['status']=='passed'
    path=kwargs['directory']/'transfer.json'
    transfer=json.loads(path.read_bytes()); transfer['received_sha256']='0'*64
    path.write_text(json.dumps(transfer))
    with pytest.raises(StateStoreError,match='transfer bytes or request binding'):
        diagnostic_probe(**kwargs)
    assert len(calls)==1


def test_diagnostic_output_validator_failure_is_separate_from_generation(tmp_path,monkeypatch):
    calls=[];kwargs=diagnostic_kwargs(tmp_path)
    fake_diagnostic_http(monkeypatch,diagnostic_stream(content='invalid formal answer'),calls)
    result=diagnostic_probe(**kwargs)
    assert result['status']=='failed' and result['reason_code']=='JSONDecodeError'
    assert result['delivery_diagnostic']['generation_status']=='completed'
    assert result['delivery_diagnostic']['task_validation']=='invalid'
    assert result['settled_attempt']['status']=='completed'
    assert len(calls)==1
