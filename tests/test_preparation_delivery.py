from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent.preparation_delivery import binding,admit,transport_allowance
from edara.agent.store_v2 import ObjectRef,StateStoreError
from test_preparation_execution import spec


class View:
    def __init__(self):
        self.objects={};self.calls=[];self.spec=spec();self.spec_ref=self.put(self.spec)
    def put(self,value):
        import hashlib,json
        sha=hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
        ref=ObjectRef('r','research_artifact','fixture',sha,1)
        self.objects[sha]=value;return ref
    def reference(self,collection,key):
        return self.spec_ref if collection=='research_artifacts' else None
    def get(self,collection,key):
        if collection=='skill_invocations':
            return dict(invocation=dict(capability_id='preparation.generate',
                inputs=dict(spec_sha256=self.spec_ref.sha256,previous_sha256='e'*64)))
        return None
    def read_object(self,ref):return self.objects[ref.sha256]
    def references(self,collection):return self.calls if collection=='model_calls' else []
    def add(self,operation,*,retry=0,phase='committed',call_id=None):
        request=req(operation);ref=self.put(request)
        row=dict(call_id=call_id or operation,request_ref=ref.as_dict(),retry=retry,phase=phase)
        self.calls.append((row['call_id'],self.put(row)));return row


def req(operation):
    return dict(operation_id=operation,parameters=dict(max_tokens=100,stream=True),
                model_identity=dict(model_id='fixture',provider='fixture'))


def test_renaming_and_restarting_do_not_reset_preparation_delivery():
    view=View()
    view.add('original:model:proposer:0')
    with pytest.raises(StateStoreError,match='targeted'):admit(view,req('renamed:model:proposer:0'))
    admit(view,req('original:model:proposer:0:output:repair'))
    view.add('original:model:proposer:0:output:repair')
    with pytest.raises(StateStoreError,match='exhausted'):admit(view,req('third:model:proposer:0:output:repair'))
    # Saved responses remain reusable without spending or creating a new attempt.
    admit(view,req('original:model:proposer:0'))


def test_preparation_does_not_double_output_or_replenish_transfer():
    view=View();old=view.add('original:model:proposer:0')
    altered=req('original:model:proposer:0:output:repair')
    altered['parameters']['max_tokens']=200
    with pytest.raises(StateStoreError,match='parameters'):admit(view,altered)
    assert transport_allowance(view,old,1)
    assert not transport_allowance(view,old,2)
    view.add('original:model:proposer:0:output:repair',retry=1)
    assert not transport_allowance(view,old,1)


def test_output_route_stops_at_original_delivery_allowance(monkeypatch):
    from edara.agent import output_context
    view=View();first=view.add('original:model:proposer:0',phase='received')
    original_get=view.get
    view.get=lambda collection,key:first if collection=='model_calls' else original_get(collection,key)
    monkeypatch.setattr(output_context,'plans_for',lambda view,operation:[])
    plan=dict(call_id=first['call_id'],operation_id='original:model:proposer:0')
    assert output_context.route(view,plan)=='context.output_compact'
    view.add('original:model:proposer:0:output:repair',phase='received')
    assert output_context.route(view,plan) is None


def test_full_preparation_funding_rejects_before_spending(tmp_path,monkeypatch):
    from test_work_continuation import setup
    from edara.agent.work_continuation import budget_evidence,check_money
    from edara.agent.preparation_delivery import admit_money,PreparationBudgetUnavailable
    from edara.llm.client import LLMClient
    store,ledger,call,now=setup(tmp_path,monkeypatch)
    try:
        evidence=budget_evidence(store.view());head=store.head()
        remaining=check_money(store.view(),evidence,0)['remaining_microusd']
        assert admit_money(store.view(),evidence,remaining)['remaining_microusd']==remaining
        with pytest.raises(PreparationBudgetUnavailable):admit_money(store.view(),evidence,remaining+1)
        assert store.head()==head and budget_evidence(store.view())==evidence
    finally:
        LLMClient.clear_budget();store.close()


@pytest.mark.parametrize('phase,role',[('preparation.generate','proposer'),('preparation.review','scientific_reviewer')])
def test_actual_request_cannot_exceed_frozen_segment(phase,role,monkeypatch):
    from edara.agent import preparation_delivery as delivery,model_budget_state,work_continuation
    fixed=dict(profile='native-preparation/v1',requirement={'scientific_rules':'fixed'},phase=phase)
    monkeypatch.setattr(delivery,'binding',lambda view,request:fixed)
    parameters=dict(max_tokens=100,temperature=0,stream=True,request_options={})
    identities={name:dict(provider='fixture',model_id=name,model_version='1') for name in ('proposer','scientific_reviewer')}
    auth={'roles':{name:dict(identity=identity,base_url='https://fixture.invalid',request_input_token_bound=1000) for name,identity in identities.items()}}
    config=dict(roles={name:dict(parameters=deepcopy(parameters)) for name in identities},
        billing_policy=dict(pricing=[dict(base_url='https://fixture.invalid',model=name,
            input_microusd_per_million_tokens=1000000,output_microusd_per_million_tokens=2000000) for name in identities]))
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda view:auth)
    monkeypatch.setattr(work_continuation,'_config',lambda view:config)
    view=SimpleNamespace(references=lambda collection:[])
    request=dict(model_identity=identities[role],parameters=deepcopy(parameters))
    baseline=delivery.facts(view,request)
    assert baseline['cost_upper_microusd']==7200
    smaller=deepcopy(request);smaller['parameters']['max_tokens']=50
    assert delivery.facts(view,smaller)==baseline
    for key,value in [('max_tokens',101),('stream',False),('request_options',{'reasoning_effort':'low'})]:
        altered=deepcopy(request);altered['parameters'][key]=value
        with pytest.raises(StateStoreError,match='frozen segment'):delivery.facts(view,altered)
    altered=deepcopy(request);altered['model_identity']['model_id']='different'
    with pytest.raises(StateStoreError,match='frozen segment'):delivery.facts(view,altered)
