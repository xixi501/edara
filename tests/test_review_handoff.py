"""Offline single-send continuation, native delivery and historical replay."""
import base64
import hashlib
import json
import shutil
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from budget_fixture import _policy
from edara.agent import review_handoff as handoff
from edara.agent.campaign_budget import create_usd_campaign
from edara.agent.contracts import canonical_json_bytes
from edara.agent.cooperative_pause import PauseRequested
from edara.agent.model_transport import DELIVERY_SCHEMA
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from test_agent_native_proposal import advance_to
from test_unified_capacity import profile_for_authorization
from test_readable_review import answer


@pytest.fixture(scope='module')
def review_seed(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('review-seed')
    monkeypatch = pytest.MonkeyPatch()
    campaign = None
    initialize=base.initialize_task
    def configure(store,root):
        nonlocal campaign
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        authorization=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        from edara.agent.model_budget_state import authorized_models
        pricing=_policy(max_cost=20000000); proto=pricing['pricing'][0]
        pricing['pricing']=[dict(proto,model=r['identity']['model_id'],response_model_aliases=[r['identity']['model_id']],base_url=r['base_url']) for r in authorized_models(authorization).values()]
        campaign=create_usd_campaign(tmp_path/'campaign',policy=pricing,scope_limits_microusd={})
        from edara.agent.campaign_pricing import amend_usd_quota_policy
        receipt=tmp_path/'campaign'/'research.json'
        amend_usd_quota_policy(campaign,expected_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),reason='Authorized fixture capacity.')
        config.update(campaign=campaign,billing_policy=pricing,model_capacity=profile_for_authorization(authorization))
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',configure)
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True)
        from edara.agent.campaign_budget import CampaignLedger
        ledger = CampaignLedger(campaign, scope_id=store.run_id)
        policy.transport.ledger = ledger
        # Prerequisites have no rejection history. Isolate the Review continuation
        # from unrelated generic evidence repeat detection in this fixture.
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        with monkeypatch.context() as prerequisites:
            prerequisites.setattr(ProposalDesignCoordinator, 'scientific_rejection_exhausted',
                lambda self, context, node, **kw: False)
            advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        reviewer=transports[1]; original=reviewer.obtain
        def paused_delivery(call_id):
            req=reviewer.journal.dispatch(call_id)
            raw=canonical_json_bytes(dict(model=reviewer.identity['model_id'],choices=[dict(finish_reason='stop',message=dict(content='',reasoning_content='fixture diagnostic'))],usage=dict(prompt_tokens=5,completion_tokens=7,total_tokens=12)))
            reviewer.journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=dict(input_tokens=5,output_tokens=7,total_tokens=12))
            raise PauseRequested()
        monkeypatch.setattr(reviewer,'obtain',paused_delivery)
        loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['reason_code']=='user_paused'
        loop.research_context.close()
        ledger.close()
    monkeypatch.undo()
    return tmp_path/'run'


@pytest.mark.parametrize('mode',['answer','final_missing','truncated','format_invalid','transport_failure'])
def test_single_trial_preserves_history_and_stops(tmp_path,monkeypatch,request,mode,review_seed):
    # Reuse only the offline prerequisite fixture; each outcome has isolated state.
    shutil.copytree(review_seed, tmp_path/'run')
    from edara.agent.store_v2 import AgentStateStoreV2
    setup = base.setup
    monkeypatch.setattr(base, 'setup', lambda *a, **kw: setup(*a, **kw, initialize=False))
    with AgentStateStoreV2.open(tmp_path/'run',codecs=tuple({(c.kind,c.schema):c for c in (*base.CODECS,*base.native.CODECS)}.values()),validators=base.VALIDATORS,
            writable=True,audit_on_open=False) as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True)
        request.addfinalizer(loop.research_context.close)
        reviewer=transports[1]; original=reviewer.obtain
        prepared=[(k,r) for k,r in store.view().references('skill_invocations') if store.view().reference('executions',k) is None]
        invocation=prepared[0][0]
        before={k:store.read_object(r) for k,r in store.view().references('model_calls')}
        from edara.agent.output_context import scientific_prompt
        from test_proposal_review_v3 import response as old_answer
        import edara.agent.model_transport as transport_module
        old_call = next(c for c in before.values() if c['phase']=='received')
        old_request = store.read_object(ObjectRef.parse(old_call['request_ref']))
        old_query = json.loads(scientific_prompt(store.view(),old_request))
        old_query['inputs'].setdefault('cross_checks', [])
        valid_old = old_answer(old_query)
        with monkeypatch.context() as saved:
            saved.setattr(transport_module, 'provider_response_content', lambda *a, **kw: json.dumps(valid_old))
            with pytest.raises(StateStoreError, match='must be reused'):
                handoff.preview(store.view(),invocation)
        plan=handoff.preview(store.view(),invocation)
        bad=dict(plan,parameters=dict(plan['parameters'],max_tokens=262144))
        with pytest.raises(StateStoreError): handoff.apply(store,bad,reason='bad',created_at=base.NOW)
        handoff.apply(store,plan,reason='One new readable Review',created_at=base.NOW)
        with pytest.raises(StateStoreError): handoff.apply(store,plan,reason='repeat',created_at=base.NOW)
        monkeypatch.setattr(reviewer,'obtain',original)
        sends=[]
        def trial_delivery(call_id):
            sends.append(call_id)
            req=reviewer.journal.record(call_id)
            req=reviewer.journal.store.read_object(ObjectRef.parse(req['request_ref']))
            assert req['parameters']['request_options']['stream'] is True
            assert req['parameters']['max_tokens']==131072
            captured = store.read_object(ObjectRef.parse(req['context_ref']))
            with pytest.raises(StateStoreError):
                reviewer.journal.prepare(invocation+':model:scientific_reviewer:999',captured,parameters=req['parameters'])
            from edara.agent.work_continuation import response_timeout, recovery_delay
            assert response_timeout(store.view(),reviewer.journal.record(call_id),1)==3600
            assert recovery_delay(store.view(),reviewer.journal.record(call_id),1) is None
            from edara.agent.output_context import scientific_prompt
            body=json.loads(scientific_prompt(store.view(),req))['inputs']
            payload=answer(body['materials'])
            # This fixture has no prior objections; live inputs do not inherit this simplification.
            assert not body['previous_findings']
            content=json.dumps(payload) if mode=='answer' else '{broken' if mode=='format_invalid' else ''
            raw=canonical_json_bytes(dict(model=reviewer.identity['model_id'],choices=[dict(finish_reason='length' if mode=='truncated' else 'stop',message=dict(content=content,reasoning_content='fixture'))],usage=dict(prompt_tokens=5,completion_tokens=7,total_tokens=12)))
            reviewer.journal.dispatch(call_id)
            if mode=='transport_failure':
                from edara.agent.call_journal import CallOutcomeUnknown
                raise CallOutcomeUnknown('Offline sent request interrupted before response.')
            reviewer.journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=dict(input_tokens=5,output_tokens=7,total_tokens=12))
            return original(call_id)
        monkeypatch.setattr(reviewer,'obtain',trial_delivery)
        loop.resume(created_at=base.NOW,verify=False)
        loop.step(created_at=base.NOW,policy_model=policy)
        if mode=='answer': loop.step(created_at=base.NOW,policy_model=policy)
        assert loop.status()['status']=='paused' and len(sends)==1 and not subject.calls
        if mode in {'final_missing','truncated','format_invalid'}:
            assert store.view().get('run_control','current')['diagnostic']['error_type']==mode
        for k,old in before.items(): assert store.view().get('model_calls',k)==old
        # Replay the identical prerequisite-only fixture routing substitution.
        # Review source, response, grant and consumption validators stay enabled.
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        original_rejection = ProposalDesignCoordinator.scientific_rejection_exhausted
        cutoff = plan['source_state_ref']['sequence']
        with monkeypatch.context() as replay:
            replay.setattr(ProposalDesignCoordinator, 'scientific_rejection_exhausted',
                lambda self, context, node, **kw: False if context.store.view.state_ref.sequence <= cutoff
                else original_rejection(self, context, node, **kw))
            assert store.verify()['verdict']=='passed'
        monkeypatch.setattr(reviewer,'obtain',lambda *_:pytest.fail('Unexpected second actual send'))
        loop.resume(created_at=base.NOW,verify=False)
        if mode=='answer': loop.step(created_at=base.NOW,policy_model=policy)
        else:
            # Response reuse can fail again, but no second native identity may be created.
            monkeypatch.setattr(reviewer,'obtain',original)
            loop.step(created_at=base.NOW,policy_model=policy)
        assert len(sends)==1 and reviewer.sends==0
