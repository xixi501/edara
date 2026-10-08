from copy import deepcopy
from types import SimpleNamespace
from contextlib import contextmanager
import json
import pytest
from edara.agent import review_cycle as cycle,proposal_review_staged as staged,review_round_closure as closure
from edara.agent.store_v2 import StateStoreError


def test_preflight_close_cli_preview_is_read_only(tmp_path,monkeypatch):
    from edara.agent import cli
    source=tmp_path/'input.json';output=tmp_path/'preview.json'
    source.write_text(json.dumps(dict(invocation_id='original')),encoding='utf-8')
    opened=[];view=object()
    @contextmanager
    def open_store(path,**kwargs):
        opened.append(kwargs);yield SimpleNamespace(view=lambda:view)
    monkeypatch.setattr(cli.runtime,'open_store',open_store)
    monkeypatch.setattr(closure,'preview',lambda actual,invocation,**kw:dict(scientific_verdict=None,automatic_dispatch=False) if actual is view and invocation=='original' else pytest.fail('wrong source'))
    monkeypatch.setattr(closure,'apply',lambda *a,**kw:pytest.fail('read only'))
    args=['research','work-continuation','review-preflight-close-preview','--run-dir',str(tmp_path/'run'),'--input',str(source),'--output',str(output)]
    assert cli.main(args)==0
    assert opened==[dict(writable=False,audit_on_open=False)]
    assert json.loads(output.read_text())['scientific_verdict'] is None
    args[2]='review-preflight-close-apply'
    assert cli.parser().parse_args(args).continuation_command==args[2]


def test_native_exhausted_preflight_closure(tmp_path,monkeypatch,request):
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
    original_setup=base.setup
    def blocked_fixture(*args,**kwargs):
        result=original_setup(*args,**kwargs)
        result[3][0].delegate.experiment_extra['subject_api']['prompt_template']+=' {unbound_fixture_parameter}'
        return result
    monkeypatch.setattr(base,'setup',blocked_fixture)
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
        sent=[];paused=False
        def obtain(call_id):
            nonlocal paused
            call=transport.journal.record(call_id)
            if call['phase'] in {'received','committed'}:return original_obtain(call_id)
            req=store.read_object(ObjectRef.parse(call['request_ref']))
            from edara.agent.output_context import scientific_prompt
            body=json.loads(scientific_prompt(store.view(),req));frozen=body['inputs']['materials']
            spec=cycle.for_operation(store.view(),req['operation_id'])
            assert spec['phase']=='goal'
            payload=unit(frozen,body['inputs']['questions'][0])
            payload['assessment']['unexpected']='Invalid private-model assertion is not revision evidence'
            missing=spec['variant']=='default'
            raw=canonical_json_bytes(dict(model=transport.identity['model_id'],choices=[dict(finish_reason='stop',message=dict(content='' if missing else json.dumps(payload),reasoning_content='private fixture trace'))],usage=dict(prompt_tokens=5,completion_tokens=7,total_tokens=12)))
            sent.append(req['operation_id']);transport.journal.dispatch(call_id)
            transport.journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=dict(input_tokens=5,output_tokens=7,total_tokens=12))
            if not paused:
                paused=True;raise PauseRequested()
            return original_obtain(call_id)
        monkeypatch.setattr(transport,'obtain',obtain)
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==1
        loop.resume(created_at=base.NOW,verify=False);loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sent)==2
        original_invocation=reviewer_port.model._operation_prefix
        from edara.agent import review_round_closure as close,review_trial_closure as old_close,research_revision
        from edara.agent.turn_state import pending_turn
        from edara.agent.model_recovery import active_calls
        from edara.agent.research_kernel import native_kernel
        from edara.agent.plan_state import read_plan
        from edara.agent.store_v2 import CommitBatch,StateUpdate
        from edara.agent.proposal_review_v3 import saved_full_inputs
        before={name:dict(store.view().references(name)) for name in ['model_calls','executions','research_artifacts','subject_calls','turn_outcomes','network_operations']}
        original_ledger=(tmp_path/'campaign'/'research.json').read_bytes()
        with pytest.raises(StateStoreError,match='earlier valid'):close.preview(store.view(),original_invocation)
        report=close.preview(store.view(),original_invocation,preflight=True)
        assert report['scientific_verdict'] is None and report['validated_units']=={}
        assert len(report['attempts'])==2
        assert report['diagnostic']['error_type']=='format_invalid'
        assert report['preflight']['issues']
        assert report['money']['next_cost_upper_microusd']==0
        assert 'private-model assertion' not in report['revision']['instructions']
        assert 'private fixture trace' not in report['revision']['instructions']
        original_saved=staged.saved_call
        with monkeypatch.context() as fault:
            def in_flight(view,inv,phase,var):
                call=original_saved(view,inv,phase,var)
                return dict(call,phase='dispatched') if var=='low' else call
            fault.setattr(staged,'saved_call',in_flight)
            with pytest.raises(StateStoreError,match='unresolved'):close.preview(store.view(),original_invocation,preflight=True)
        for field,value in [('preflight',{}),('call_ids',[]),('attempts',[]),('budget_evidence',{}),('snapshot_ref',{})]:
            bad=deepcopy(report);bad[field]=value
            with pytest.raises(StateStoreError,match='preview changed'):close.apply(store,bad,reason='wrong',created_at=base.NOW)
        close.apply(store,report,reason='Offline exhausted round with deterministic blockers',created_at=base.NOW)
        with pytest.raises(StateStoreError):close.preview(store.view(),original_invocation,preflight=True)
        assert before=={name:dict(store.view().references(name)) for name in before}
        assert pending_turn(store.view()) is None
        assert all(c['phase']=='committed' for _,c in active_calls(store.view()))
        assert old_close.resume_blocker(store.view())=='closed_review_requires_matching_revision'
        with pytest.raises(StateStoreError):loop.resume(created_at=base.NOW,verify=False)
        last=report['attempts'][-1]
        with pytest.raises(StateStoreError,match='Closed Review cannot execute'):
            old_close.validate_transition(store.view(),CommitBatch((StateUpdate('model_calls',last['call_id'],ObjectRef.parse(last['call_ref'])),),reason='forbidden'))
        current_view=store.view();prospective_ref=ObjectRef.parse(last['call_ref'])
        network_view=SimpleNamespace(references=current_view.references,read_object=lambda ref:dict(invocation_id=last['call_id']) if ref==prospective_ref else current_view.read_object(ref))
        with pytest.raises(StateStoreError,match='another network'):
            close.validate_transition(network_view,CommitBatch((StateUpdate('network_operations','forbidden',prospective_ref),),reason='forbidden'))
        frozen=saved_full_inputs(store.view(),original_invocation)
        with pytest.raises(StateStoreError,match='unchanged experiment'):cycle.require_changed_experiment(store.view(),frozen)
        revision=report['revision'];target=revision['target_ref']['sha256']
        with pytest.raises(StateStoreError):research_revision.apply(store,expected=store.head(),target=target,instructions='Different revision',created_at=base.NOW)
        research_revision.apply(store,expected=store.head(),target=target,instructions=revision['instructions'],execution_id=report['producer_invocation_id'],created_at=base.NOW)
        assert old_close.resume_blocker(store.view()) is None
        turn=native_kernel(store.view()).prepare_turn(plan=read_plan(store.view()))
        assert any(a['action_type']=='propose_plan_delta' for a in turn.legal_actions)
        assert not any(a['action_type']=='execute_skill' and a['plan_node_id']==report['plan_node_id'] for a in turn.legal_actions)
        loop.resume(created_at=base.NOW,verify=False)
        assert loop.status()['status']=='running' and not subject.calls and len(sent)==2
        assert (tmp_path/'campaign'/'research.json').read_bytes()==original_ledger
        assert store.verify()['verdict']=='passed'


@pytest.mark.parametrize('fault',['stale','empty','wrong_experiment'])
def test_preflight_proof_rejects_stale_or_empty(monkeypatch,fault):
    from edara.agent import execution_preflight as ep,effective_budget as eb
    from edara.agent.skill_contracts import canonical_sha256 as digest
    experiment={'original':'science'}
    proof=dict(schema_version=ep.SCHEMA,experiment_sha256=digest(experiment),issues=[dict(kind='analysis_capability_gap',blocks='collection')])
    saved=deepcopy(proof)
    if fault=='stale':saved['issues']=[]
    if fault=='empty':proof['issues']=[];saved=deepcopy(proof)
    if fault=='wrong_experiment':proof['experiment_sha256']='0'*64;saved=deepcopy(proof)
    monkeypatch.setattr(ep,'execution_preflight',lambda *a,**kw:proof)
    monkeypatch.setattr(ep,'frozen_subject_config',lambda v:{})
    monkeypatch.setattr(eb,'budget_arguments',lambda *a,**kw:{})
    view=SimpleNamespace(get=lambda *a:dict(invocation=dict(source_state_ref={})))
    with pytest.raises(StateStoreError,match='reproducible frozen blockers'):
        closure.preflight_proof(view,'original',dict(experiment=experiment,execution_preflight=saved))


@pytest.mark.parametrize('fault',['missing','reserved','different','valid'])
def test_delivery_fee_binding(fault):
    from edara.agent.store_v2 import ObjectRef
    saved=dict(reservation_id='call-original',base_url='fixture',model='fixture',input_token_upper_bound=100,
        output_token_limit=20,reserved_tokens=120,reserved_cost_microusd=40,status='reserved')
    billed=dict(saved,status='completed',charged_cost_microusd=25)
    if fault=='reserved':billed['status']='reserved'
    if fault=='different':billed['reserved_cost_microusd']=0
    evidence=dict(receipt_utf8=json.dumps(dict(attempts=[] if fault=='missing' else [billed])))
    ref=ObjectRef('fixture','model_response','edara.agent-model-response/v1','0'*64,1)
    view=SimpleNamespace(read_blob=lambda r:json.dumps(dict(budget_attempt=saved)).encode())
    attempt=dict(response_ref=ref.as_dict())
    if fault=='valid':closure.check_accounted_deliveries(view,[attempt],evidence)
    else:
        with pytest.raises(StateStoreError,match='reservation'):closure.check_accounted_deliveries(view,[attempt],evidence)
