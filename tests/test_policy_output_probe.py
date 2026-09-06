import json
import pytest
from evaluation.policy_output_probe import cases,probe_policy
from edara.agent.discovery_planning import selected_node
from edara.agent.policy import _DECISION_ACTION_TYPE
from edara.llm.client import LLMClient
from test_agent_campaign_budget import campaign


def setup(tmp_path,monkeypatch,case_id,damage=None):
    view=cases()[case_id]; calls=[]
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):
            action=next(a for a in view['legal_actions'] if a['action_type']!='pause')
            decision=dict(schema_version='edara.agent-policy-decision/v2',
                decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']),
                selected_action_id=action['action_id'],reason_code='synthetic_probe',add_nodes=[],research_intent=None)
            if decision['decision_type']=='plan_delta':
                decision.update(add_nodes=[selected_node(action)],research_intent=view['research_intent'])
            if damage=='material':decision['add_nodes'][0]['dependencies']=['unselected-source']
            if damage=='action':decision['selected_action_id']='invented-action'
            content='' if damage=='empty' else '{bad' if damage=='json' else json.dumps(decision)
            return json.dumps(dict(model='deepseek-v4-flash',usage=dict(prompt_tokens=40,completion_tokens=10,total_tokens=50),
                choices=[dict(finish_reason='stop',message={'content':content})])).encode()
    def request(client,request,endpoint):
        calls.append(json.loads(request.data));return Response()
    monkeypatch.setattr(LLMClient,'_open_live',request)
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-not-a-secret')
    kwargs=dict(view=view,observation_id='synthetic-one',directory=tmp_path/'probe',
        campaign=campaign(tmp_path/'campaign')|{'bucket':'research'},model='deepseek-v4-flash',
        base_url='https://api.deepseek.com',api_key_env='DEEPSEEK_API_KEY',parameters=dict(
            max_tokens=32768,temperature=1,json_mode=True,request_options={'thinking':{'type':'enabled'}},response_format_json=True))
    return kwargs,calls


@pytest.mark.parametrize('case_id',['execute','plan','feedback'])
def test_policy_probe_accepts_exact_input_binding_and_reuses_delivery(tmp_path,monkeypatch,case_id):
    kwargs,calls=setup(tmp_path,monkeypatch,case_id)
    result=probe_policy(**kwargs)
    assert result['status']=='passed'
    assert result['decision']['decision_type']==('execute_action' if case_id=='execute' else 'plan_delta')
    assert probe_policy(**kwargs)==result and len(calls)==1
    assert calls[0]['response_format']=={'type':'json_object'}
    assert json.loads(calls[0]['messages'][1]['content'])['sources']==[]
    second=probe_policy(**(kwargs|{'observation_id':'synthetic-two','directory':tmp_path/'second'}))
    assert second['status']=='passed' and len(calls)==2
    assert second['budget']['attempted_calls']==2


@pytest.mark.parametrize('damage',['material','action','empty','json'])
def test_policy_probe_rejects_wrong_material_and_empty_response(tmp_path,monkeypatch,damage):
    kwargs,calls=setup(tmp_path,monkeypatch,'plan',damage)
    result=probe_policy(**kwargs)
    assert result['status']=='failed' and result['response_sha256']
    if damage=='empty':assert result['reason_code']=='model_output_empty'
    assert probe_policy(**kwargs)==result and len(calls)==1
    assert result['budget']['attempted_calls']==1
