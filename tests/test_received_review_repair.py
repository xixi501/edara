"""A paid-response boundary survives consumer repair without sending again."""
import base64
import hashlib
from copy import deepcopy
import json
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from budget_fixture import _policy
from edara.errors import ArtifactValidationError
from edara.agent import engineering_repair as repair, runtime, model_capacity, stage_checkpoints as cp
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign, read_campaign_report
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import DELIVERY_SCHEMA
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
from edara.agent.research_work_policy import FULL_POLICY
from edara.agent.stage_boundary import arm
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from test_agent_native_proposal import advance_to
from test_unified_capacity import profile_for_authorization


def test_received_review_repair_preserves_calls_and_reauthorizes_after_replay(tmp_path, monkeypatch, request):
    campaign = None
    initialize = base.initialize_task
    def configure(store, root):
        nonlocal campaign
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        from edara.agent.model_budget_state import authorized_models
        pricing = _policy()
        prototype = pricing['pricing'][0]
        pricing['pricing'] = [dict(prototype, model=role['identity']['model_id'],
            response_model_aliases=[role['identity']['model_id']], base_url=role['base_url'])
            for role in authorized_models(authorization).values()]
        campaign = create_usd_campaign(tmp_path/'campaign', policy=pricing, scope_limits_microusd={})
        from edara.agent.campaign_pricing import amend_usd_quota_policy
        receipt = tmp_path/'campaign'/'research.json'
        amend_usd_quota_policy(campaign, expected_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),
            reason='Fixture uses the authorized development monetary policy.')
        config.update(campaign=campaign, billing_policy=pricing, model_capacity=profile_for_authorization(authorization))
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(base, 'initialize_task', configure)
    with base.open_store(tmp_path/'source') as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused', monkeypatch, full=True)
        request.addfinalizer(loop.research_context.close)
        ledger = CampaignLedger(campaign, scope_id=store.run_id)
        request.addfinalizer(ledger.close)
        policy.transport.ledger = ledger
        arm(store, created_at=base.NOW)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        reviewer = transports[1]
        obtain = reviewer.obtain
        truncated = []
        def first_truncates(call_id):
            if not truncated:
                req = reviewer.journal.dispatch(call_id)
                usage = dict(input_tokens=5, output_tokens=req['parameters']['max_tokens'])
                usage['total_tokens'] = sum(usage.values())
                raw = canonical_json_bytes(dict(model=reviewer.identity['model_id'],
                    choices=[dict(finish_reason='length', message=dict(content=''))],
                    usage=dict(prompt_tokens=5, completion_tokens=usage['output_tokens'], total_tokens=usage['total_tokens'])))
                reviewer.journal.save_response(call_id, canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,
                    provider_response_base64=base64.b64encode(raw).decode(), budget_attempt=None)), usage=usage)
                truncated.append(call_id)
                reviewer.sends += 1
            return obtain(call_id)
        monkeypatch.setattr(reviewer, 'obtain', first_truncates)
        reducer = ProposalDesignCoordinator.reduce_execution
        def broken_consumer(self, context, execution):
            if execution['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY:
                raise ArtifactValidationError('Proposal evidence gap spans multiple target atoms.')
            return reducer(self, context, execution)
        with monkeypatch.context() as fault:
            fault.setattr(ProposalDesignCoordinator, 'reduce_execution', broken_consumer)
            with pytest.raises(ArtifactValidationError, match='multiple target atoms'):
                loop.step(created_at=base.NOW, policy_model=policy)
        loop.pause(created_at=base.NOW, reason_code='engineering_failure', diagnostic=dict(
            error_type='ArtifactValidationError', message='Proposal evidence gap spans multiple target atoms.'))
        received = {key:store.read_object(ref) for key,ref in store.view().references('model_calls')
            if store.read_object(ref)['phase'] == 'received'}
        assert len(received) == 2
        specs = [skill.skill_spec for _,skill in sorted(loop.registry._skills.items())]
        monkeypatch.setattr(runtime, 'skill_specs', lambda config:specs)
        sources = {'agent/received-review-fixture.py':'c'*64}
        monkeypatch.setattr(runtime, 'package_sources', lambda:sources)
        changes = cp.change_template(cp.effective_sources(store.view()), sources)
        for row in changes['changes']:
            row.update(invalidates_from='design_ready', reason='Consumer-only source upgrade; original requests unchanged.')
        report = repair.preview(store, changes, sources, reason='Retain received Review for corrected consumption.')
        assert report['repair']['schema_version'] == 'edara.engineering-repair/v4'
        assert len(report['repair']['retained_calls']) == 2 and 'seed' not in report['repair']
        ledger.close()
        head, balance = store.head(), read_campaign_report(campaign)
        codecs, validators = tuple(store._codecs.values()), store._validators
        repair.apply(store, report, tmp_path/'successor', created_at=base.NOW)
        assert store.head() == head and read_campaign_report(campaign) == balance
    with AgentStateStoreV2.open(tmp_path/'successor', codecs=codecs, validators=validators, writable=True) as child:
        original_setup = base.setup
        monkeypatch.setattr(base, 'setup', lambda *a, **kw:original_setup(*a, **kw, initialize=False))
        loop, policy, subject, transports = fixture.setup(child, tmp_path/'unused', monkeypatch, full=True)
        request.addfinalizer(loop.research_context.close)
        assert repair.active_repair(child.view()) is None and repair.pending_repair(child.view()) is None
        assert not set(received) & repair.superseded_call_ids(child.view())
        profile = deepcopy(model_capacity.generic_profile(child.view()))
        assert model_capacity.current_grant(child.view()) is None
        with pytest.raises(StateStoreError, match='active model'):
            model_capacity.preview(child.view(), profile)
        from edara.agent.model_budget_state import validate_model_call_budget
        with pytest.raises(StateStoreError, match='saved responses only'):
            validate_model_call_budget(child.view(), dict(phase='prepared'))
        for transport in transports:
            monkeypatch.setattr(transport, 'response', lambda *_:pytest.fail('A saved Review attempted a provider call.'))
        loop.resume(created_at=base.NOW, verify=False)
        loop.step(created_at=base.NOW, policy_model=policy)
        status = loop.step(created_at=base.NOW, policy_model=policy)
        assert status['reason_code'] == 'capacity_reauthorization_required'
        assert all(t.sends == 0 for t in transports) and not subject.calls
        assert read_campaign_report(campaign) == balance
        for key, old in received.items():
            now = child.view().get('model_calls', key)
            assert now['phase'] == 'committed'
            for field in ('request_ref', 'response_ref', 'usage'):
                assert now[field] == old[field]
        profile['roles']['scientific_reviewer']['initial_max_tokens'] = 131072
        preview = model_capacity.preview(child.view(), profile)
        model_capacity.apply(child, preview, expected_state_ref=child.head().as_dict(),
            created_at=base.NOW, reason='Authorized future whole Review starts at 128K.')
        assert model_capacity.generic_profile(child.view()) == profile
        assert child.verify()['verdict'] == 'passed'
