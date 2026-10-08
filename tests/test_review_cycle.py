from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from edara.agent import review_cycle as cycle,proposal_review_staged as staged
from edara.agent.store_v2 import StateStoreError
from test_staged_review import inputs,all_units,final


def grant():
    return dict(original_parameters=dict(max_tokens=131072,temperature=0,json_mode=True,response_format_json=True,request_options={}))


def test_parameters_are_explicit_and_low_does_not_rewrite_default():
    before=grant();original=deepcopy(before)
    assert cycle.parameters(before,'goal','default')==dict(before['original_parameters'],max_tokens=16384,request_options={'stream':True})
    assert cycle.parameters(before,'final','low')['request_options']=={'stream':True,'reasoning_effort':'low'}
    assert cycle.parameters(before,'final','repair')['max_tokens']==32768
    assert before==original
    with pytest.raises(StateStoreError):cycle.parameters(before,'goal','unbounded_retry')


def test_operation_restores_exact_phase_parameters():
    row=dict(invocation_id='inv',input_bounds={'goal':12345,'final':54321},authorization_ref={})
    view=SimpleNamespace(get=lambda collection,key:row,read_object=lambda ref:grant())
    with pytest.MonkeyPatch.context() as m:
        m.setattr(cycle.ObjectRef,'parse',lambda value:value)
        for phase,timeout,cap in [('goal',900,16384),('final',1800,32768)]:
            result=cycle.for_operation(view,staged.operation('inv',phase,'low'))
            assert result['response_timeout_seconds']==timeout
            assert result['parameters']['max_tokens']==cap
            assert result['parameters']['request_options']['stream'] is True
        assert cycle.for_operation(view,'inv:model:scientific_reviewer:0') is None
        with pytest.raises(StateStoreError):cycle.for_operation(view,staged.operation('inv','missing','default'))


@pytest.mark.parametrize('category,allowed',[('answer',None),('final_missing','low'),('truncated','repair'),('format_invalid','repair'),('empty',None)])
def test_recovery_requires_observed_matching_failure(monkeypatch,category,allowed):
    from edara.agent import proposal_review_v3
    frozen=inputs()
    monkeypatch.setattr(proposal_review_v3,'saved_full_inputs',lambda *a:frozen)
    monkeypatch.setattr(staged,'saved_call',lambda *a:object())
    monkeypatch.setattr(staged,'classify',lambda *a:(category,None,'precise defect'))
    for variant in ['low','repair']:
        if variant==allowed:
            body=json.loads(staged.expected_messages(SimpleNamespace(get=lambda *a:dict(schema_version=cycle.UTF8_ROUND_SCHEMA)),'inv','goal',variant)['prompt'])
            assert body['inputs']['materials']==frozen
            if variant=='repair':assert body['delivery_correction']=={'category':category,'error':'precise defect'}
        else:
            with pytest.raises(StateStoreError):staged.expected_messages(SimpleNamespace(get=lambda *a:dict(schema_version=cycle.UTF8_ROUND_SCHEMA)),'inv','goal',variant)


def test_saved_valid_unit_prevents_requesting_recovery(monkeypatch):
    frozen=inputs();unit=all_units(frozen)['goal'];calls=[]
    monkeypatch.setattr(staged,'saved_call',lambda view,inv,phase,variant:calls.append(variant) or object())
    monkeypatch.setattr(staged,'classify',lambda *a:('answer',unit,None))
    assert staged.recovered_unit(object(),'inv',frozen,'goal',{})==unit
    assert calls==['default']


def test_both_failed_strategies_cannot_become_a_scientific_result(monkeypatch):
    monkeypatch.setattr(staged,'saved_call',lambda *a:object())
    monkeypatch.setattr(staged,'classify',lambda *a:('final_missing',None,'no final'))
    with pytest.raises(StateStoreError,match='remains invalid'):
        staged.recovered_unit(SimpleNamespace(get=lambda *a:None),'inv',inputs(),'goal',{})


def test_material_change_revalidates_saved_unit(monkeypatch):
    frozen=inputs();u=all_units(frozen)['E1'];changed=deepcopy(frozen);changed['evidence_view']['evidence']=[]
    with pytest.raises(staged.ModelOutputError):staged.validate_unit(u,changed,'E1')


@pytest.mark.parametrize('semantic',[False,True,'dialogue','prospective'])
def test_native_round_resume_low_and_independent_rejection(tmp_path,monkeypatch,request,semantic):
    """Isolated native dispatch/audit; cycle admission antecedent tested separately."""
    import base64,hashlib
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from budget_fixture import _policy
    from edara.agent import runtime,model_budget_state
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.campaign_budget import create_usd_campaign,CampaignLedger
    from edara.agent.campaign_pricing import amend_usd_quota_policy
    from edara.agent.cooperative_pause import PauseRequested
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    from edara.agent.model_transport import DELIVERY_SCHEMA
    from test_agent_native_proposal import advance_to
    from test_unified_capacity import profile_for_authorization
    from test_staged_review import unit
    if semantic in {'dialogue','prospective'}:
        from edara.agent import scientific_dialogue
        from test_final_adjudication import context
        ctx=context();ctx.update(mode='adjudication',completed_rounds=3,reason='three_completed_exchanges')
        monkeypatch.setattr(scientific_dialogue,'final_review_context',lambda v,i:deepcopy(ctx))
    initialize=base.initialize_task;campaign=None
    def configure(store,root):
        nonlocal campaign
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        pricing=_policy(max_cost=20000000);proto=pricing['pricing'][0]
        proto.update(input_microusd_per_million_tokens=120000,output_microusd_per_million_tokens=400000)
        pricing['pricing']=[dict(proto,model=r['identity']['model_id'],response_model_aliases=[r['identity']['model_id']],base_url=r['base_url']) for r in model_budget_state.authorized_models(auth).values()]
        campaign=create_usd_campaign(tmp_path/'campaign',policy=pricing,scope_limits_microusd={})
        ledger=tmp_path/'campaign'/'research.json'
        amend_usd_quota_policy(campaign,expected_receipt_sha256=hashlib.sha256(ledger.read_bytes()).hexdigest(),reason='Offline capacity fixture')
        config.update(campaign=campaign,billing_policy=pricing,model_capacity=profile_for_authorization(auth))
        if semantic=='prospective':
            config['roles']={'scientific_reviewer':{'parameters':dict(max_tokens=32768,temperature=0,response_format_json=True,request_options={})}}
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',configure)
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True)
        request.addfinalizer(loop.research_context.close)
        ledger=CampaignLedger(campaign,scope_id=store.run_id);request.addfinalizer(ledger.close)
        policy.transport.ledger=ledger
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        original_routing=ProposalDesignCoordinator.scientific_rejection_exhausted
        monkeypatch.setattr(ProposalDesignCoordinator,'scientific_rejection_exhausted',lambda *a,**kw:False)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        reviewer_port=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer
        real_review=reviewer_port.review_design
        monkeypatch.setattr(reviewer_port,'review_design',lambda **kw:(_ for _ in ()).throw(PauseRequested()))
        loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused'
        monkeypatch.setattr(reviewer_port,'review_design',real_review)
        # The test isolates the new dispatcher from the already separately tested
        # failed-trial/explicit-revision admission path, without relaxing its validators.
        def admitted(view):
            from edara.agent.work_continuation import _config
            return dict(policy=deepcopy(cycle.POLICY),closure_refs=[],revision_refs=[],
                reviewer_identity=transports[1].identity,campaign=_config(view)['campaign'],
                original_parameters=deepcopy(reviewer_port.model.parameters))
        monkeypatch.setattr(cycle,'facts',admitted)
        if semantic=='prospective':
            assert cycle.current(store.view()) is None
            monkeypatch.setattr(scientific_dialogue,'enabled',lambda v:True)
        else:
            report=cycle.preview(store.view());cycle.apply(store,report,reason='Offline dispatcher fixture',created_at=base.NOW)
        if semantic:
            from edara.agent.resume_state import ensure_implementation_binding
            ensure_implementation_binding(store,sources={'fixture':'a'*64},
                skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)],created_at=base.NOW)
        transport=transports[1];original_obtain=transport.obtain
        def wire(messages,*,max_tokens,temperature,json_mode,request_options_override):
            return dict(model=transport.identity['model_id'],messages=messages,max_tokens=max_tokens,temperature=temperature,**request_options_override)
        transport.client=SimpleNamespace(_build_payload=wire)
        sent=[];paused=False
        issue=dict(rule_id='method_error',evidence_ids=[],message='Synthetic independent synthesis requires a scientific revision.')
        def obtain(call_id):
            nonlocal paused
            call=transport.journal.record(call_id)
            if call['phase'] in {'received','committed'}:return original_obtain(call_id)
            req=store.read_object(ObjectRef.parse(call['request_ref']))
            from edara.agent.output_context import scientific_prompt
            body=json.loads(scientific_prompt(store.view(),req));frozen=body['inputs']['materials']
            assert 'private fixture trace' not in scientific_prompt(store.view(),req)
            assert 'reasoning_content' not in body
            spec=cycle.for_operation(store.view(),req['operation_id']);phase=spec['phase'];variant=spec['variant']
            assert req['parameters']==spec['parameters']
            from edara.agent.review_semantics import CONTRACT
            assert spec['round']['schema_version']==(cycle.DIALOGUE_ROUND_SCHEMA if semantic in {'dialogue','prospective'} else cycle.SEMANTIC_ROUND_SCHEMA if semantic else cycle.EXPLICIT_ROUND_SCHEMA)
            from edara.agent.proposal_final_adjudication import CONTRACT as dialogue_contract
            assert body['output_contract_version']==(dialogue_contract if semantic in {'dialogue','prospective'} else CONTRACT if semantic else cycle.OUTPUT_CONTRACT)
            if semantic in {'dialogue','prospective'}:assert body['inputs']['scientific_dialogue']==ctx
            assert body['output_schema']['additionalProperties'] is False
            from edara.agent.work_continuation import response_timeout,recovery_delay
            assert response_timeout(store.view(),call,123)==(1800 if phase=='final' else 900)
            assert recovery_delay(store.view(),call,1)==30 and recovery_delay(store.view(),call,2) is None
            if phase=='final':
                units=body['inputs']['question_reviews']
                payload=dict(assessments=[units[q['question_id']]['assessment'] for q in staged.readable.questions(frozen)],issues=[issue],finding_dispositions=[],stage_dispositions=[])
                cross=next(r for r in payload['assessments'] if r['question_id']=='cross_material')
                cross.update(status='blocking',issue_indexes=[0])
            else:payload=unit(frozen,body['inputs']['questions'][0])
            if semantic:
                payload['limitation_dispositions' if phase=='final' else 'limitations']=[]
                payload['comment_dispositions' if phase=='final' else 'comments']=[]
            if semantic in {'dialogue','prospective'} and phase=='final':payload['final_limitations']=[]
            missing=phase=='hypothesis' and variant=='default'
            raw=canonical_json_bytes(dict(model=transport.identity['model_id'],choices=[dict(finish_reason='stop',message=dict(content=('invalid JSON' if semantic else '') if missing else json.dumps(payload),reasoning_content='private fixture trace'))],usage=dict(prompt_tokens=5,completion_tokens=7,total_tokens=12)))
            sent.append(req['operation_id']);transport.journal.dispatch(call_id)
            transport.journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=dict(input_tokens=5,output_tokens=7,total_tokens=12))
            if phase=='goal' and not paused:
                paused=True;raise PauseRequested()
            return original_obtain(call_id)
        monkeypatch.setattr(transport,'obtain',obtain)
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==1 and not subject.calls
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert len(sent)==len(set(sent)) and sum(':goal:' in x for x in sent)==1
        assert sum(':hypothesis:' in x for x in sent)==2
        assert not subject.calls
        rows=[view for key,ref in store.view().references('executions') if (view:=store.view().read_object(ref))['skill_result']['outputs'].get('ledger_sha256')]
        last=rows[-1]['skill_result']
        assert last['outputs']['accepted'] is False
        if semantic in {'dialogue','prospective'}:
            from edara.agent.proposal_final_adjudication import SCHEMA as dialogue_schema
            dossiers=[store.view().read_object(ref) for _,ref in store.view().references('research_artifacts') if ref.object_schema==dialogue_schema]
            assert len(dossiers)==1 and dossiers[0]['dialogue_context']==ctx
            assert cycle.current(store.view())['schema_version']==(cycle.DIALOGUE_SCHEMA if semantic=='prospective' else cycle.SCHEMA)
            assert sum(':final:' in x for x in sent)==1
        assert store.verify()['verdict']=='passed'


@pytest.mark.parametrize('schema,expected',[
    ('edara.proposal-review-dossier/v6',{'missing','format','truncated'}),
    ('edara.proposal-review-dossier/v3',{'old','truncated'})])
def test_recovered_receipts_remain_audited(schema,expected,monkeypatch):
    from edara.agent import proposal_review_v3 as legacy
    rows=[dict(call_id=k,status=v) for k,v in [('missing','final_missing'),('format','format_invalid'),('old','invalid'),('truncated','truncated'),('valid','answer')]]
    monkeypatch.setattr(legacy,'audit_review',lambda *a:SimpleNamespace(dossier=dict(schema_version=schema,attempts=rows)))
    assert legacy.audit_recovery_calls(None,None,None,None)==expected


def test_recursive_dependencies_are_frozen_and_invalid_ancestors_rejected():
    class Ref:
        def __init__(self,k):self.k=k
        def as_dict(self):return {'key':self.k}
    nodes={'review':dict(state='ready',dependencies=['method']),
        'method':dict(state='verified',dependencies=['candidate']),
        'candidate':dict(state='verified',dependencies=[])}
    view=SimpleNamespace(reference=lambda c,k:Ref(k) if k in nodes else None,
        read_object=lambda r:dict(node=nodes[r.k]),get=lambda c,k:dict(node=nodes[k]))
    assert cycle.dependency_refs(view,'review')=={'candidate':{'key':'candidate'},'method':{'key':'method'}}
    nodes['candidate']['state']='invalidated'
    with pytest.raises(StateStoreError):cycle.dependency_refs(view,'review')
    nodes['candidate'].update(state='verified',dependencies=['method'])
    with pytest.raises(StateStoreError):cycle.dependency_refs(view,'review')


def test_full_round_budget_refuses_before_any_request(monkeypatch):
    from edara.agent import work_continuation, model_budget_state
    from edara.llm.budget import LLMBudgetError
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda v: {'roles':{'scientific_reviewer':{'request_input_token_bound':100}}})
    monkeypatch.setattr(work_continuation,'check_money',lambda v,e,n: dict(remaining_microusd=50,next_cost_upper_microusd=n))
    monkeypatch.setattr(cycle,'round_cost',lambda v,b,semantics=None:60)
    with pytest.raises(LLMBudgetError):cycle.funded_round(None,None,{'goal':90,'final':100})
    with pytest.raises(StateStoreError):cycle.funded_round(None,None,{'goal':101})


def test_billing_override_restored_even_when_saved_reservation_fails(monkeypatch):
    from edara.agent.model_transport import JournalModelTransport
    client=SimpleNamespace(billing_prompt_token_upper_bound=900,billing_completion_token_upper_bound=800,
        base_url='https://fixture',model='fixture',_build_payload=lambda *a,**k:{})
    transport=object.__new__(JournalModelTransport);transport.client=client
    transport.journal=SimpleNamespace(store=SimpleNamespace(view=lambda:None))
    transport.ledger=SimpleNamespace(receipt=lambda:{'attempts':[dict(reservation_id='r',base_url='https://fixture',model='fixture',input_token_upper_bound=1,output_token_limit=1)]})
    monkeypatch.setattr(cycle,'for_operation',lambda *a:dict(input_bound=200))
    recovery=SimpleNamespace(row=lambda:dict(reservation_id='r'))
    req=dict(operation_id='op',messages=[],parameters=dict(max_tokens=100,temperature=0,request_options={}))
    with pytest.raises(StateStoreError):
        with transport._saved_billing_bounds(req,recovery):pytest.fail('Invalid reservation entered send scope')
    assert (client.billing_prompt_token_upper_bound,client.billing_completion_token_upper_bound)==(900,800)
    with transport._saved_billing_bounds(req,None):
        assert (client.billing_prompt_token_upper_bound,client.billing_completion_token_upper_bound)==(200,100)
    assert (client.billing_prompt_token_upper_bound,client.billing_completion_token_upper_bound)==(900,800)


def test_only_exact_revision_review_consumer_can_remain_pending(monkeypatch):
    from edara.agent import research_revision as revision
    first=dict(request_id='a',consumer=dict(inputs={'x':'bound'}));second=dict(request_id='b')
    monkeypatch.setattr(revision,'pending_requests',lambda v:[first,second])
    monkeypatch.setattr(revision,'review_consumer_request',lambda *a:first)
    prepared=dict(invocation=dict(plan_node_id='review',inputs={'x':'bound'}))
    assert cycle.unresolved_before_review(None,prepared)==[second]
    prepared['invocation']['inputs']={'x':'other'}
    assert cycle.unresolved_before_review(None,prepared)==[first,second]


@pytest.mark.parametrize('status,existing,subject',[('running',False,False),('paused',True,False),('paused',False,True)])
def test_cycle_authority_cannot_repeat_or_admit_running_subject_work(monkeypatch,status,existing,subject):
    monkeypatch.setattr(cycle,'current',lambda v: {'granted':True} if existing else None)
    view=SimpleNamespace(get=lambda c,k:dict(status=status),references=lambda c:[('subject',{})] if subject else [])
    with pytest.raises(StateStoreError):cycle.facts(view)


def test_staged_transport_replacement_keeps_stream_effort_caps_and_deadline(monkeypatch):
    from edara.agent import work_continuation
    parameters=cycle.parameters(grant(),'hypothesis','low')
    req=dict(operation_id=staged.operation('inv','hypothesis','low'),parameters=parameters)
    row=dict(invocation_id='inv',input_bounds={'hypothesis':100},authorization_ref={'authority':True})
    view=SimpleNamespace(get=lambda c,k:row if c==cycle.ROUNDS else None,read_object=lambda r:grant() if r.get('authority') else req)
    monkeypatch.setattr(cycle.ObjectRef,'parse',lambda r:r)
    for index in [0,1]:
        call=dict(request_ref={'request':True},retry=dict(index=index))
        spec=cycle.for_call(view,call)
        assert spec['parameters']==parameters
        assert work_continuation.response_timeout(view,call,3600)==900
        assert work_continuation.recovery_delay(view,call,2) is None
