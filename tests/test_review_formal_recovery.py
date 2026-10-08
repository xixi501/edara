from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from edara.agent import review_cycle as cycle, proposal_review_staged as staged, review_formal_recovery as recovery
from edara.agent.store_v2 import StateStoreError
from test_staged_review import inputs, all_units, final


def test_schema_and_conflict_diagnostics():
    import jsonschema
    frozen=inputs();units=all_units(frozen);payload=deepcopy(units['hypothesis'])
    schema=recovery.output_schema(frozen,'hypothesis')
    jsonschema.validate(payload,schema)
    jsonschema.validate(final(units),recovery.output_schema(frozen,'final'))
    payload['assessment'].pop('source_refs')
    payload['assessment'].update(required_source='/candidate',source_field='falsification_rule',issue_indexes=[0])
    payload['issues']=[dict(rule_id='method_error',evidence_ids=[],message='Explicit scientific issue.')]
    original=deepcopy(payload)
    problems=recovery.diagnostics(payload,frozen,'hypothesis','Invalid scientific assessment.')
    assert problems[1]['missing_keys']==['source_refs']
    assert problems[1]['unexpected_keys']==['required_source','source_field']
    assert 'disagree' in problems[2]['message']
    assert payload==original
    with pytest.raises(jsonschema.ValidationError):jsonschema.validate(payload,schema)
    with pytest.raises(staged.ModelOutputError):staged.validate_unit(payload,frozen,'hypothesis')


def test_formal_strategy_is_single_and_exact(monkeypatch):
    monkeypatch.setattr(recovery,'current',lambda *a:dict(remaining_phases=['hypothesis'],source_phase='hypothesis',response_ref='r',frozen_inputs_sha256=staged.digest({})))
    monkeypatch.setattr(recovery,'failure_facts',lambda *a:({}, {'answer':'original'},dict(response_ref='r'),'bad keys'))
    assert recovery.after(None,'i','hypothesis','reasoning_low','format_invalid')=='formal_repair'
    for phase,var,category in [('hypothesis','formal_repair','format_invalid'),('goal','reasoning_low','format_invalid'),('hypothesis','reasoning_low','truncated'),('hypothesis','low','format_invalid')]:
        assert recovery.after(None,'i',phase,var,category) is None
    monkeypatch.setattr(recovery,'failure_facts',lambda *a:(_ for _ in ()).throw(StateStoreError('No complete answer')))
    assert recovery.after(None,'i','hypothesis','reasoning_low','format_invalid') is None


def test_dossier_cannot_omit_failed_low():
    from edara.agent.store_v2 import ObjectRef
    from edara.errors import ArtifactValidationError
    frozen=inputs();units=all_units(frozen);answer=final(units);attempts=[];receipts=[];usages=[]
    for phase in [*units,'final']:
        variants=([('default','truncated'),('repair','truncated'),('reasoning_low','format_invalid'),('formal_repair','answer')] if phase=='hypothesis' else
            [('default','truncated'),('reasoning_low','format_invalid'),('formal_repair','answer')] if phase=='method' else [('default','answer')])
        for variant,status in variants:
            receipt={'fixture':phase+variant};receipts.append(receipt);usages.append({})
            payload=answer if phase=='final' else units[phase]
            attempts.append(dict(phase=phase,variant=variant,status=status,call_id='call-'+phase+variant,receipt_sha256=staged.digest(receipt),payload_sha256=staged.digest(payload) if status=='answer' else None))
    def ref(kind,schema):return ObjectRef('fixture',kind,schema,'1'*64,1).as_dict()
    result=staged.make_result(frozen,units,answer,attempts,receipts,usages,ref('review_cycle_round',cycle.UTF8_ROUND_SCHEMA),
        reasoning_ref=ref('review_reasoning_recovery','edara.review-reasoning-recovery/v1'),formal_ref=ref('review_formal_recovery',recovery.SCHEMA))
    assert result.dossier['schema_version']==staged.FORMAL_SCHEMA
    for mutation in ('omit_low','omit_policy','omit_truncation','fail_formal'):
        bad=deepcopy(result.dossier)
        if mutation=='omit_low':bad['attempts']=[r for r in bad['attempts'] if r['variant']!='reasoning_low']
        elif mutation=='omit_policy':bad.pop('formal_recovery_ref')
        elif mutation=='omit_truncation':bad['attempts']=[r for r in bad['attempts'] if r['variant']!='default']
        else:next(r for r in bad['attempts'] if r['variant']=='formal_repair')['status']='format_invalid'
        with pytest.raises(ArtifactValidationError):staged.validate_dossier(bad)


def test_native_formal_correction_preserves_history(tmp_path,monkeypatch,request):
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
        report=cycle.preview(store.view());cycle.apply(store,report,reason='Offline dispatcher fixture',created_at=base.NOW)
        transport=transports[1];original_obtain=transport.obtain
        def wire(messages,*,max_tokens,temperature,json_mode,request_options_override):
            return dict(model=transport.identity['model_id'],messages=messages,max_tokens=max_tokens,temperature=temperature,**request_options_override)
        transport.client=SimpleNamespace(_build_payload=wire)
        sent=[];paused=False;cited_paused=False;reasoning_paused=False;formal_paused=False
        issue=dict(rule_id='method_error',evidence_ids=[],message='Synthetic independent synthesis requires a scientific revision.')
        def obtain(call_id):
            nonlocal paused,cited_paused,reasoning_paused,formal_paused
            call=transport.journal.record(call_id)
            if call['phase'] in {'received','committed'}:return original_obtain(call_id)
            req=store.read_object(ObjectRef.parse(call['request_ref']))
            from edara.agent.output_context import scientific_prompt
            body=json.loads(scientific_prompt(store.view(),req));frozen=body['inputs']['materials']
            spec=cycle.for_operation(store.view(),req['operation_id']);phase=spec['phase'];variant=spec['variant']
            assert req['parameters']==spec['parameters']
            from edara.agent.work_continuation import response_timeout,recovery_delay
            assert response_timeout(store.view(),call,123)==(1800 if phase=='final' else 900)
            assert recovery_delay(store.view(),call,1)==(None if variant in {'cited_low','reasoning_low','formal_repair'} else 30) and recovery_delay(store.view(),call,2) is None
            if variant=='cited_low':
                assert req['parameters']['request_options']=={'stream':True,'reasoning_effort':'low'}
                assert spec['transport_replacements']==0
                assert body['delivery_correction']['original_formal_answer']['assessment']['source_refs']==['/research_goal']
                assert body['delivery_correction']['citation_contract']['concrete_paths']
            if variant=='reasoning_low':
                assert req['parameters']['request_options']=={'stream':True,'reasoning_effort':'low'}
                assert spec['transport_replacements']==0
                assert body['delivery_correction']['category']=='reasoning_only_truncated'
                assert 'private fixture trace' not in json.dumps(body)
            if variant=='formal_repair':
                assert req['parameters']['request_options']=={'stream':True,'reasoning_effort':'low'}
                assert spec['transport_replacements']==0
                correction=body['delivery_correction']
                assert correction['original_formal_answer']['assessment']['required_source']
                assert len(correction['diagnostics'])>=3
                assert correction['output_json_schema']['additionalProperties'] is False
                assert 'private fixture trace' not in json.dumps(body)
            if phase=='final':
                units=body['inputs']['question_reviews']
                payload=dict(assessments=[units[q['question_id']]['assessment'] for q in staged.readable.questions(frozen)],issues=[issue],finding_dispositions=[],stage_dispositions=[])
                cross=next(r for r in payload['assessments'] if r['question_id']=='cross_material')
                cross.update(status='blocking',issue_indexes=[0])
            else:payload=unit(frozen,body['inputs']['questions'][0])
            missing=(phase=='goal' and variant=='repair' or phase=='hypothesis' and variant in {'default','repair'} or phase=='method' and variant=='default')
            if phase=='goal' and variant=='default': payload['assessment']['source_refs']=['/research_goal']
            if variant=='reasoning_low':
                payload['assessment'].pop('source_refs')
                payload['assessment'].update(required_source='/candidate',source_field='falsification_rule',issue_indexes=[0])
                payload['issues']=[issue]
            raw=canonical_json_bytes(dict(model=transport.identity['model_id'],choices=[dict(finish_reason='length' if missing else 'stop',message=dict(content='' if missing else json.dumps(payload),reasoning_content='private fixture trace'))],usage=dict(prompt_tokens=5,completion_tokens=7,total_tokens=12)))
            sent.append(req['operation_id']);transport.journal.dispatch(call_id)
            transport.journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=dict(input_tokens=5,output_tokens=7,total_tokens=12))
            if phase=='goal' and not paused:
                paused=True;raise PauseRequested()
            if variant=='cited_low' and not cited_paused:
                cited_paused=True;raise PauseRequested()
            if variant=='reasoning_low' and not reasoning_paused:
                reasoning_paused=True;raise PauseRequested()
            if variant=='formal_repair' and not formal_paused:
                formal_paused=True;raise PauseRequested()
            return original_obtain(call_id)
        monkeypatch.setattr(transport,'obtain',obtain)
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==1 and not subject.calls
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==2
        from edara.agent import review_citation_recovery as recovery
        original_invocation=reviewer_port.model._operation_prefix
        preview=recovery.preview(store.view(),original_invocation,'goal')
        stale=deepcopy(preview);stale['input_bound']+=1
        with pytest.raises(StateStoreError,match='stale'):recovery.apply(store,stale,reason='fixture',created_at=base.NOW)
        recovery.apply(store,preview,reason='Exact fake citation recovery',created_at=base.NOW)
        with pytest.raises(StateStoreError):recovery.preview(store.view(),original_invocation,'goal')
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==3
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==5
        from edara.agent import review_reasoning_recovery as rr
        proof=staged.saved_call(store.view(),original_invocation,'goal','cited_low')['call_id']
        plan=rr.preview(store.view(),original_invocation,'hypothesis',proof)
        bad=deepcopy(plan);bad['remaining_phases']=[]
        with pytest.raises(StateStoreError):rr.apply(store,bad,reason='stale',created_at=base.NOW)
        rr.apply(store,plan,reason='Exact bounded reasoning strategy',created_at=base.NOW)
        with pytest.raises(StateStoreError):rr.preview(store.view(),original_invocation,'hypothesis',proof)
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==6
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==6
        from edara.agent import review_formal_recovery as fr
        grant=fr.preview(store.view(),original_invocation,'hypothesis')
        stale=deepcopy(grant);stale['input_bounds']['hypothesis']+=1
        with pytest.raises(StateStoreError):fr.apply(store,stale,reason='stale',created_at=base.NOW)
        fr.apply(store,grant,reason='Explicit schema with full formal failure',created_at=base.NOW)
        with pytest.raises(StateStoreError):fr.preview(store.view(),original_invocation,'hypothesis')
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==7
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert len(sent)==len(set(sent)) and sum(':goal:' in x for x in sent)==3
        assert sum(':cited_low' in x for x in sent)==1
        assert sum(':hypothesis:' in x for x in sent)==4
        assert sum(':method:' in x for x in sent)==3
        assert not any(':method:repair' in x for x in sent)
        assert sum(':reasoning_low' in x for x in sent)==2
        assert sum(':formal_repair' in x for x in sent)==2
        assert not subject.calls
        rows=[view for key,ref in store.view().references('executions') if (view:=store.view().read_object(ref))['skill_result']['outputs'].get('ledger_sha256')]
        last=rows[-1]['skill_result']
        assert last['outputs']['accepted'] is False
        assert store.verify()['verdict']=='passed'
