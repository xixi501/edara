"""Bounded evidence recovery: real journals and gates, synthetic model responses."""
import json

import pytest

from edara.agent import checkpoint_recovery as recovery, stage_checkpoints as cp, runtime
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError
from edara.agent.context_structured_encoding import WIRE_ENCODING


def recover_at_anchor(store, loop, policy, transports, tmp_path, monkeypatch):
    from test_agent_native_proposal import advance_to
    from native_proposal_fixture import NOW
    from edara.agent.campaign_budget import CampaignLedger
    from edara.agent.task_state import read_task_root
    from edara.agent.turn_state import pending_turn
    from edara.agent.failed_work import project
    from edara.agent.engineering_repair import assert_active_scope

    # Preserve an actual invalid output and the selected repair, not a made-up
    # successful anchor. No old pending call is activated in the successor.
    advance_to(loop, policy, recovery.ANCHOR)
    original = transports[0].response
    monkeypatch.setattr(transports[0], 'response', lambda prompt: {})
    loop.step(created_at=NOW, policy_model=policy)
    monkeypatch.setattr(transports[0], 'response', original)
    assert project(store.view())['failures']
    advance_to(loop, policy, recovery.ANCHOR)
    pending = pending_turn(store.view())
    assert pending is not None
    loop.pause(created_at=NOW, reason_code='context_management_blocked')
    head = store.head()
    failed = project(store.view())['failures']
    root = read_task_root(store.view())
    config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
    campaign = config['campaign']
    with CampaignLedger(campaign, scope_id=store.run_id) as ledger:
        ledger.bind_request('source-failed-call', 'a' * 64)
        ledger.reserve(base_url='https://provider.test/v1', model='model-a',
            input_token_upper_bound=100, output_token_limit=100)
        assert ledger.scope_budget_summary()['allocations'][0]['charged_cost_microusd'] == 300
    sources = dict(runtime.package_sources(), fixture='a' * 64)
    monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
    specs = [s.skill_spec for _, s in sorted(loop.registry._skills.items())]
    monkeypatch.setattr(runtime, 'skill_specs', lambda config: specs)
    changes = cp.change_template(cp.effective_sources(store.view()), sources)
    for change in changes['changes']:
        change.update(invalidates_from='design_ready', reason='Version explicit wire and retain reviewed Evidence.')
    report = cp.preview(store, changes, sources, wire_encoding=WIRE_ENCODING)
    assert report['schema_version'] == recovery.PREVIEW
    assert report['selected']['stage'] == 'evidence_ready'
    assert report['source_tail']['failed_work']['failures'] == failed
    assert report['budget_owner_scope'] == store.run_id
    assert report['budget_allocation_owners'] == [store.run_id]
    assert report['scope_budget']['allocations'][0]['charged_cost_microusd'] == 300
    destination = tmp_path/'successor'
    prefix = store.view(StateRef.parse(report['selected']['state_ref']))
    inherited = dict(prefix.references('executions'))
    from edara.agent.model_budget_state import model_budget_usage
    from edara.agent.run_control import run_usage
    original_models, original_usage = model_budget_usage(store.view()), run_usage(store.view())
    result = cp.restore(store, report, destination, created_at=NOW)
    assert store.head() == head
    assert result['new_model_calls'] == 0 and result['status'] == 'paused'
    assert result['prefix_audit']['verdict'] == 'passed'
    assert cp.restore(store, report, tmp_path/'other-destination', created_at=NOW)['destination'] == str(destination)
    assert not (tmp_path/'other-destination').exists()
    with CampaignLedger(campaign, scope_id=store.run_id) as ledger:
        with pytest.raises(StateStoreError, match='successor'):
            assert_active_scope(store, ledger)
    import native_proposal_fixture as f
    with f.open_store(destination) as child:
        assert dict(child.view().references('executions')) == inherited
        assert pending_turn(child.view()) is None
        assert recovery.inherited_failures(child.view()) == failed
        assert project(child.view())['failures'] == failed
        assert model_budget_usage(child.view()) == original_models
        assert run_usage(child.view()) == original_usage
        summary = child.view().get('run_summaries', 'current')
        if summary is not None:
            assert summary['budget']['usage'] == original_usage
        assert cp.ancestor_scopes(child.view()) == [store.run_id]
        from edara.agent.context_wire_policy import effective
        assert effective(child.view()) == WIRE_ENCODING
        assert effective(child.view(StateRef.parse(report['selected']['state_ref']))) is None
        with CampaignLedger(campaign, scope_id=result['branch_id'], ancestor_scopes=cp.ancestor_scopes(child.view())) as ledger:
            assert_active_scope(child, ledger)
            allocation = ledger.scope_budget_summary()['allocations'][0]
            assert allocation['limit_microusd'] == 24_000_000
            assert allocation['charged_cost_microusd'] == 300
            # A successor can briefly have a lower journal sequence than the
            # source tail. Do not weaken the existing next-claim monotonic gate.
            assert child.head().sequence < head.sequence
            with pytest.raises(StateStoreError, match='predecessor'):
                ledger.claim_engineering_repair(lineage_id=result['ownership_claim']['lineage_id'],
                    source_head=child.head().as_dict(), source_scope=result['branch_id'],
                    preview_sha256='d' * 64, destination=tmp_path/'counter-reset', created_at=NOW)
            assert ledger.repair_claims() == [result['ownership_claim']]
            # The Policy snapshot must see the same inherited scope cap as
            # the sending Gate, including the source's unresolved reservation.
            evidence = ledger.budget_evidence()
            assert evidence['ancestor_scopes'] == [store.run_id]
            from edara.agent.effective_budget import scope_remaining
            assert scope_remaining(evidence) == 24_000_000 - 300
        ordinary = cp.preview(child, changes, sources)
        assert ordinary['selected'] is None
        with pytest.raises(StateStoreError, match='Evidence checkpoint|repair allowance'):
            cp.preview(child, changes, sources, wire_encoding=WIRE_ENCODING)
    return destination, report


def test_recovered_evidence_completes_native_proposal_and_rejects_retired_export(tmp_path, monkeypatch):
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, recover=True)


def assert_native_context_capacity_boundary(store):
    """40k is this synthetic fixture's frozen cap, not a production allowance."""
    from edara.agent.context_management import pending_plans
    from edara.agent.research_context import request_token_upper_bound
    from edara.agent.research_memory import context_query, CAPSULE_V5_SCHEMA
    from edara.agent.execution_state import read_skill_executions
    view = store.view()
    assert view.get('run_control', 'current')['reason_code'] == 'context_management_blocked'
    plans = pending_plans(view)
    assert len(plans) == 1
    plan = plans[0][2]
    assert plan['capability_id'] == 'proposal.method.design'
    assert plan['budget']['input_limit'] == 40_000
    assert plan['snapshot']['wire_encoding'] == WIRE_ENCODING
    assert request_token_upper_bound(plan['snapshot']['messages']) > 40_000
    assert plan['call_id'] is None
    completed = [e for e in read_skill_executions(view)
                 if e['skill_invocation']['capability_id'].startswith('proposal.')]
    assert [e['skill_invocation']['capability_id'] for e in completed][-3:] == [
        recovery.ANCHOR, 'proposal.hypothesis.compose', 'proposal.hypothesis.select']
    assert all(e['skill_result']['status'] == 'completed' for e in completed)
    capsules = []
    for _, ref in view.references('model_calls'):
        call = store.read_object(ref)
        request = store.read_object(ObjectRef.parse(call['request_ref']))
        capsule = store.read_object(ObjectRef.parse(request['context_ref']))
        if capsule['schema_version'] == CAPSULE_V5_SCHEMA:
            capsules.append(capsule)
    assert len(capsules) == 3 and all(row['wire_encoding'] == WIRE_ENCODING for row in capsules)
    assert any('synthesize_problem' in context_query(row) for row in capsules)
    assert not any('design_method' in context_query(row) for row in capsules)


def test_recovered_real_context_preserves_capacity_gate(tmp_path, monkeypatch):
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch,
        recover=True, native_context=True)


def test_anchor_structural_repair_bound_cannot_be_reset_by_old_failure_or_new_spec(monkeypatch):
    from edara.agent import execution_state, output_feedback
    rows = []
    class View:
        def version_sequence(self, collection, key):
            return 10 if collection == 'checkpoint_continuations' else int(key)
        def reference(self, collection, key):
            return key
    monkeypatch.setattr(recovery, 'current', lambda view: ('saved', dict(branch_id='branch', anchor_structural_repairs=1)))
    monkeypatch.setattr(execution_state, 'read_skill_executions', lambda view: rows)
    invocation = dict(capability_id=recovery.ANCHOR)
    def failure(sequence, reason='model_output_invalid'):
        return dict(skill_invocation=dict(capability_id=recovery.ANCHOR, invocation_id=str(sequence)),
                    skill_result=dict(reason_code=reason))
    rows.append(failure(9))
    assert recovery.exhausted_anchor(View(), invocation) is None
    rows.append(failure(11))
    assert recovery.exhausted_anchor(View(), invocation) is None
    rows.append(failure(12))
    assert output_feedback.exhausted_operation(View(), invocation) == '12'
    assert recovery.exhausted_anchor(View(), dict(capability_id='proposal.method.design')) is None
