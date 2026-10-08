from copy import deepcopy
from types import SimpleNamespace
from contextlib import contextmanager
import json
import pytest
from edara.agent import review_cycle as cycle,proposal_review_staged as staged,review_round_closure as closure
from edara.agent.store_v2 import StateStoreError


def test_round_close_cli_preview_is_read_only(tmp_path,monkeypatch):
    from edara.agent import cli
    source=tmp_path/'input.json';output=tmp_path/'preview.json'
    source.write_text(json.dumps(dict(invocation_id='original')),encoding='utf-8')
    opened=[];view=object()
    @contextmanager
    def open_store(path,**kwargs):
        opened.append(kwargs);yield SimpleNamespace(view=lambda:view)
    monkeypatch.setattr(cli.runtime,'open_store',open_store)
    monkeypatch.setattr(closure,'preview',lambda actual,invocation:dict(scientific_verdict=None,automatic_dispatch=False) if actual is view and invocation=='original' else pytest.fail('wrong source'))
    monkeypatch.setattr(closure,'apply',lambda *a,**kw:pytest.fail('read only'))
    args=['research','work-continuation','review-round-close-preview','--run-dir',str(tmp_path/'run'),'--input',str(source),'--output',str(output)]
    assert cli.main(args)==0
    assert opened==[dict(writable=False,audit_on_open=False)]
    assert json.loads(output.read_text())['scientific_verdict'] is None
    args[2]='review-round-close-apply'
    assert cli.parser().parse_args(args).continuation_command==args[2]


def test_native_exhausted_round_closes_into_revision(tmp_path,monkeypatch,request):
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
            if phase=='goal' and variant=='cited_low':
                payload['issues']=[issue];payload['assessment'].update(status='blocking',issue_indexes=[0])
            if variant=='formal_repair':
                payload['issues']=[issue];payload['assessment'].update(status='no_blocker',issue_indexes=[0])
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
        assert loop.status()['status']=='paused' and len(sent)==7
        from edara.agent import review_round_closure as close,review_trial_closure as old_close,research_revision
        from edara.agent.turn_state import pending_turn
        from edara.agent.model_recovery import active_calls
        from edara.agent.research_kernel import native_kernel
        from edara.agent.plan_state import read_plan
        from edara.agent.store_v2 import CommitBatch,StateUpdate
        before={name:dict(store.view().references(name)) for name in ['model_calls','executions','research_artifacts','subject_calls','turn_outcomes','network_operations']}
        original_ledger=(tmp_path/'campaign'/'research.json').read_bytes()
        report=close.preview(store.view(),original_invocation)
        assert report['scientific_verdict'] is None and set(report['validated_units'])=={'goal'}
        assert len(report['attempts'])==7
        assert report['diagnostic']['error_type']=='format_invalid'
        assert 'no whole-design acceptance or rejection exists' in report['revision']['instructions']
        # An unresolved current send, omitted blocker, or available strategy must not close.
        original_saved=staged.saved_call
        with monkeypatch.context() as fault:
            def in_flight(view,inv,phase,var):
                call=original_saved(view,inv,phase,var)
                return dict(call,phase='dispatched') if phase=='hypothesis' and var=='formal_repair' else call
            fault.setattr(staged,'saved_call',in_flight)
            with pytest.raises(StateStoreError,match='unresolved'):close.preview(store.view(),original_invocation)
        bad=deepcopy(report);bad['validated_units']['goal']['issues']=[]
        with pytest.raises(StateStoreError,match='preview changed'):close.apply(store,bad,reason='wrong',created_at=base.NOW)
        close.apply(store,report,reason='Offline exhausted round with valid partial blocker',created_at=base.NOW)
        with pytest.raises(StateStoreError):close.preview(store.view(),original_invocation)
        assert before=={name:dict(store.view().references(name)) for name in before}
        assert pending_turn(store.view()) is None
        assert all(c['phase']=='committed' for _,c in active_calls(store.view()))
        assert old_close.resume_blocker(store.view())=='closed_review_requires_matching_revision'
        with pytest.raises(StateStoreError):loop.resume(created_at=base.NOW,verify=False)
        last=report['attempts'][-1]
        with pytest.raises(StateStoreError,match='Closed Review cannot execute'):
            old_close.validate_transition(store.view(),CommitBatch((StateUpdate('model_calls',last['call_id'],ObjectRef.parse(last['call_ref'])),),reason='forbidden'))
        # Fake delivery skips HTTP; test the network guard with a prospective
        # operation while retaining the real closure registry.
        current_view=store.view();prospective_ref=ObjectRef.parse(last['call_ref'])
        network_view=SimpleNamespace(references=current_view.references,read_object=lambda ref:dict(invocation_id=last['call_id']) if ref==prospective_ref else current_view.read_object(ref))
        with pytest.raises(StateStoreError,match='another network'):
            close.validate_transition(network_view,CommitBatch((StateUpdate('network_operations','forbidden',prospective_ref),),reason='forbidden'))
        revision=report['revision'];target=revision['target_ref']['sha256']
        with pytest.raises(StateStoreError):research_revision.apply(store,expected=store.head(),target=target,instructions='Different revision',created_at=base.NOW)
        research_revision.apply(store,expected=store.head(),target=target,instructions=revision['instructions'],execution_id=report['producer_invocation_id'],created_at=base.NOW)
        assert old_close.resume_blocker(store.view()) is None
        turn=native_kernel(store.view()).prepare_turn(plan=read_plan(store.view()))
        assert any(a['action_type']=='propose_plan_delta' for a in turn.legal_actions)
        assert not any(a['action_type']=='execute_skill' and a['plan_node_id']==report['plan_node_id'] for a in turn.legal_actions)
        loop.resume(created_at=base.NOW,verify=False)
        assert loop.status()['status']=='running' and not subject.calls and len(sent)==7
        assert (tmp_path/'campaign'/'research.json').read_bytes()==original_ledger
        assert store.verify()['verdict']=='passed'
