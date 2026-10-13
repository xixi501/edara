"""Recovery keeps budget ownership and does not offer exhausted paid remedies."""
from types import SimpleNamespace
import pytest
from edara.agent import effective_budget as budget, output_feedback as feedback
from edara.agent.store_v2 import ObjectRef, StateStoreError


@pytest.mark.parametrize('legacy', [False, True])
def test_response_continuation_requires_ancestor_evidence_and_its_claim(tmp_path, monkeypatch, legacy):
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    from edara.agent import stage_checkpoints as cp
    from test_effective_budget import _setup, _policy, f
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000,
        max_tokens=20000000), scope_limits_microusd={})
    with f.open_store(tmp_path/'run', create=True) as store:
        _setup(store, binding, monkeypatch)
        monkeypatch.setattr(cp, 'latest_continuation', lambda view:dict(
            schema_version='edara.checkpoint-continuation/v9', branch_id=store.run_id,
            campaign_claim={'unowned': True}))
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            if legacy:
                evidence = ledger.budget_evidence()
                evidence['schema_version'] = budget.EVIDENCE
                evidence.pop('ancestor_scopes'); evidence.pop('ownership_claims')
                monkeypatch.setattr(ledger, 'budget_evidence', lambda:evidence)
            with pytest.raises(StateStoreError, match='inherited budget|ownership claim'):
                budget.capture(store, ledger)
        assert not store.view().references('effective_budgets')


def test_exhausted_stage_does_not_reenter_the_paid_policy_menu(monkeypatch):
    from edara.agent import plan_state, checkpoint_recovery, proposal_delivery_admission as admission
    ref = ObjectRef('fixture', 'prepared', 'fixture/v1', 'a'*64, 1)
    request_ref = ObjectRef('fixture', 'request', 'fixture/v1', 'b'*64, 1)
    invocation = dict(plan_node_id='failed-node', capability_id='proposal.method.design')
    request = dict(operation_id='invocation:model:proposer:0')
    view = SimpleNamespace(read_object=lambda r:dict(invocation=invocation) if r==ref else request,
        get=lambda group,key:dict(request_ref=request_ref.as_dict()))
    monkeypatch.setattr(plan_state, 'read_plan', lambda view:dict(nodes=[dict(node_id='failed-node', state='failed')]))
    monkeypatch.setattr(feedback, 'feedbacks', lambda view:[dict(prepared_ref=ref.as_dict(), call_ids=['call'])])
    monkeypatch.setattr(feedback, 'feedback_applicable', lambda *args:True)
    monkeypatch.setattr(checkpoint_recovery, 'exhausted_anchor', lambda *args:None)
    checked = []
    def exhausted(view, actual):
        checked.append(actual)
        return False
    monkeypatch.setattr(admission, 'response_repair_available', exhausted)
    assert feedback.repair_choices(SimpleNamespace(store=SimpleNamespace(view=view))) == []
    assert checked == [request]


@pytest.mark.parametrize('capacity_takeover', [False, True])
def test_response_status_does_not_invent_legacy_parts(tmp_path, monkeypatch, capacity_takeover):
    from edara.agent import engineering_repair as repair
    from edara.agent.run_control import run_status
    from edara.agent.proposal_repair_seed import RESPONSE_SEED
    import control_fixture as f
    with f.open_store(tmp_path/'run', create=True) as store:
        f.setup(store, initialize=True)
        window = dict(window_id='one-explicit-window', max_stage_remedies=1)
        record = dict(schema_version=repair.CAPACITY_REPAIR if capacity_takeover else repair.RESPONSE_REPAIR, source_invocation_id='old',
            capability_id='proposal.hypothesis.select', lineage_id='lineage',
            superseded_call_ids=['saved-comparison'], helper_history=[],
            seed=dict(schema_version=RESPONSE_SEED), response_window=window)
        monkeypatch.setattr(repair, 'active_repair', lambda view:record)
        monkeypatch.setattr(repair, 'pending_repair', lambda view:record)
        status = run_status(store.view())['engineering_repair']
        assert status['response_window'] == window
        assert status['draft_status'] == 'unvalidated_development_feedback'
        assert status['successor_status'] == 'not_started'
        assert 'part_status' not in status and 'cumulative_part_attempts' not in status
