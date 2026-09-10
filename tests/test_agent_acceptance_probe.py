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
