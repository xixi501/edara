"""Checkpoint evaluator isolation and original-ledger recovery, without paid calls."""
import io
import json
from types import SimpleNamespace
import pytest

from edara.agent.campaign_budget import create_usd_campaign
from edara.agent.decisions import service_config, SERVICE, MODEL, BASE_URL
from edara.agent.store_v2 import StateStoreError, digest
from edara.llm.client import LLMClient
from evaluation import direction_checkpoint as cp
from test_agent_decisions import answer


@pytest.fixture(autouse=True)
def deny_unmocked_network(monkeypatch):
    def denied(*args,**kwargs):
        raise AssertionError('Offline checkpoint test attempted an unmocked network request.')
    monkeypatch.setattr(LLMClient,'_open_live',denied)


def setup(tmp_path, monkeypatch):
    from budget_fixture import _policy, BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
    policy = _policy()
    setting = service_config()
    policy['pricing'].append(dict(base_url=BASE_URL,model=MODEL,response_model_aliases=setting['response_models'],
        input_microusd_per_million_tokens=42000,output_microusd_per_million_tokens=0,
        source_checked_on='2026-09-29',source_url='https://openrouter.ai/typesafe/jev-1.13'))
    binding = create_usd_campaign(tmp_path/'campaign',policy=policy,scope_limits_microusd={'local-comparison':1000000})
    reviewer = dict(base_url=CHAT_URL,api_key_env='DEEPSEEK_API_KEY',identity=dict(model_id=CHAT_MODEL),
        parameters=dict(max_tokens=1000,temperature=0,request_options={},response_format_json=True))
    config = dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')),
        roles=dict(scientific_reviewer=reviewer),decision_services={SERVICE:setting})
    body = dict(schema_version=cp.SCHEMA,source_state_ref={'sequence':1},checkpoint_kind='candidate_selection',
        provenance={'c1':{'candidate_sha256':'a'*64}},model_state=dict(question='A generic uncertainty',
        resources={'budget':1},candidates={'c1':dict(hypothesis={'claim':'A bounded claim'},method={'design':'A comparison'},
        evidence={'evidence':[{'fact':'Contemporary evidence'}]})}),exclusion='fixture')
    snapshot = dict(body,checkpoint_id=digest(body))
    view = SimpleNamespace(state_ref=SimpleNamespace(as_dict=lambda:body['source_state_ref']))
    monkeypatch.setattr(cp,'capture',lambda *args,**kwargs:snapshot)
    import edara.agent.task_state as task_state
    # ObjectRef fields mirror the actual immutable capsule reference.
    from edara.agent.store_v2 import ObjectRef
    capsule = ObjectRef('fixture', 'run_capsule', 'edara.run-capsule/v1', 'f'*64, 1).as_dict()
    original_read = task_state.read_task_root
    # Lazy imports in another module may retain this function after teardown.
    # It must therefore delegate every real store to the original authority.
    monkeypatch.setattr(task_state,'read_task_root',lambda state:
        {'config_capsule':capsule} if state is view else original_read(state))
    frozen_bytes = json.dumps(config).encode()
    view.read_blob = lambda ref: frozen_bytes
    monkeypatch.setenv('JEV','fixture-only')
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixture-only')
    return config,snapshot,view,CHAT_MODEL


@pytest.mark.parametrize('interrupt_before_blind',[False,True])
def test_checkpoint_blind_inputs_replay_and_content_guard(tmp_path,monkeypatch,interrupt_before_blind):
    config,snapshot,view,chat_model = setup(tmp_path,monkeypatch)
    sent=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):
            super().__init__(raw);self.headers={'Content-Length':str(len(raw))}
    def open_live(self,request,url,trace):
        payload=json.loads(request.data)
        sent.append(payload)
        assert 'SECRET_POLICY_CHOICE' not in json.dumps(payload)
        trace.begin();trace.finish('success');trace.before_write()
        if payload['model']==MODEL:
            result=answer(payload)
        else:
            body=json.loads(payload['messages'][-1]['content'])
            content=dict(items=[dict(question_id=key,score=2,confidence=.5,rationale='Limited by available evidence.')
                for key in body['questions']])
            result=dict(model=chat_model,choices=[dict(finish_reason='stop',message=dict(content=json.dumps(content)))],
                usage=dict(prompt_tokens=100,completion_tokens=100,total_tokens=200))
        return Response(json.dumps(result).encode())
    monkeypatch.setattr(LLMClient,'_open_live',open_live)
    root=tmp_path/'pilot'
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs=dict(source_view=view,root=root,config=config,ledger=ledger,policy_choice='SECRET_POLICY_CHOICE')
        if interrupt_before_blind:
            original=cp.PilotCalls.chat
            def interrupt(*args,**kw):
                raise InterruptedError('Saved Jev response; blind call has not started.')
            with monkeypatch.context() as interrupted:
                interrupted.setattr(cp.PilotCalls,'chat',interrupt)
                with pytest.raises(InterruptedError):
                    cp.run_checkpoint(snapshot,**kwargs)
            assert len(sent)==1 and ledger.receipt()['totals']['attempted_calls']==1
        first=cp.run_checkpoint(snapshot,**kwargs)
        before=ledger.receipt()['totals']
        assert len(first['evaluations'])==4
        assert all('probabilities' in row['jev'] for row in first['evaluations'])
        assert cp.run_checkpoint(snapshot,**kwargs)==first
        assert ledger.receipt()['totals']==before and len(sent)==2
        altered=snapshot|{'model_state':dict(future_result='leaked')}
        altered['checkpoint_id']=digest({k:v for k,v in altered.items() if k!='checkpoint_id'})
        with pytest.raises(StateStoreError,match='committed contemporary'):
            cp.run_checkpoint(altered,**kwargs)
        assert len(sent)==2
        for key, changed in [('campaign',dict(config['campaign'],directory='D:/other')),
                ('roles',dict(scientific_reviewer=dict(config['roles']['scientific_reviewer'],api_key_env='OTHER')))]:
            with pytest.raises(StateStoreError,match='source run frozen'):
                cp.run_checkpoint(snapshot,**dict(kwargs,config=dict(config,**{key:changed})))
        assert len(sent)==2
    with cp.CheckpointLedger(config['campaign']) as ledger:
        assert ledger.pilot_spent()==first['cumulative_pilot_cost_microusd']


def test_missing_material_is_not_a_negative_score():
    payload,unavailable=cp.payload_for({'model_state':dict(resources=None,candidates={'c1':dict(hypothesis='Question')})})
    assert list(payload['questions'])==['c1_uncertainty_reduction']
    assert len(unavailable)==3 and all(row['status']=='not_evaluable' for row in unavailable)
    _, unavailable = cp.payload_for({'model_state':dict(resources=None,candidates={'c1':dict(
        hypothesis='Question', evidence={'schema_version':'edara.proposal-model-input/v1','evidence':[]})})})
    assert len(unavailable)==3


def test_checkpoint_limit_preserves_unknown_cost_and_original_total(tmp_path,monkeypatch):
    from edara.llm.budget import LLMBudgetError
    monkeypatch.setattr(cp,'PILOT_LIMIT_MICROUSD',10000)
    config,_,_,_=setup(tmp_path,monkeypatch)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        ledger.bind_request(cp.PREFIX+'unknown','a'*64)
        row=ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=230000,output_token_limit=1)
        ledger.retain_uncertain(row,'fixture_interrupted')
        spent=ledger.pilot_spent()
        assert spent>9000
    with cp.CheckpointLedger(config['campaign']) as ledger:
        ledger.bind_request(cp.PREFIX+'next','b'*64)
        with pytest.raises(LLMBudgetError,match='pilot allowance'):
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=20000,output_token_limit=1)
        assert ledger.pilot_spent()==spent
        assert ledger.receipt()['totals']['charged_cost_microusd']==spent


def test_checkpoint_count_cannot_reset_by_restarting_pilot(tmp_path,monkeypatch):
    config,snapshot,view,_=setup(tmp_path,monkeypatch)
    # Isolate the persisted count from evaluators. The module-level network
    # guard rejects any accidental transport dispatch.
    monkeypatch.setattr(cp,'payload_for',lambda point:(dict(state=point['model_state'],questions={}),[]))
    for index in range(4):
        body={k:v for k,v in snapshot.items() if k!='checkpoint_id'}
        body['provenance']={'c1':{'candidate_sha256':str(index)*64}}
        point=dict(body,checkpoint_id=digest(body))
        monkeypatch.setattr(cp,'capture',lambda *args,point=point,**kwargs:point)
        with cp.CheckpointLedger(config['campaign']) as ledger:
            kwargs=dict(source_view=view,root=tmp_path/('point-'+str(index)),config=config,ledger=ledger)
            if index==3:
                with pytest.raises(StateStoreError,match='three real checkpoints'):
                    cp.run_checkpoint(point,**kwargs)
            else:
                assert cp.run_checkpoint(point,**kwargs)['evaluations']==[]
            assert ledger.receipt()['totals']['attempted_calls']==0
