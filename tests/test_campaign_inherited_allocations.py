"""Continuation scopes cannot obtain a fresh generation allocation."""
from pathlib import Path

import pytest

from budget_fixture import BASE_URL, MODEL, _policy
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.store_v2 import StateStoreError
from edara.llm.budget import LLMBudgetError
from test_engineering_repair import HEAD, claim


def reserve(ledger, name, *, tokens=40):
    ledger.bind_request(name, name[0] * 64)
    return ledger.reserve(base_url=BASE_URL, model=MODEL,
                          input_token_upper_bound=tokens, output_token_limit=10)


def test_repair_successor_inherits_paid_uncertain_and_reserved_generation_cost(tmp_path):
    from edara.agent.effective_budget import scope_remaining
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(max_cost=300),
                                  scope_limits_microusd={'original': 180, 'judging': 120})
    with CampaignLedger(binding, scope_id='original') as ledger:
        paid = reserve(ledger, 'a')
        ledger.reconcile(paid, response_model=MODEL, prompt_tokens=40,
                         completion_tokens=10, total_tokens=50)
        uncertain = reserve(ledger, 'b')
        ledger.retain_uncertain(uncertain, 'connection_lost')
        successor = claim(ledger, tmp_path / 'successor')['successor_scope']
    # Derive ownership from the durable claim even without caller-supplied ancestry.
    with CampaignLedger(binding, scope_id=successor) as ledger:
        allocation = ledger.scope_budget_summary()['allocations'][0]
        assert allocation['owner_scope'] == 'original'
        assert allocation['charged_cost_microusd'] == 120
        reserve(ledger, 'c')
        assert ledger.scope_budget_summary()['allocations'][0]['charged_cost_microusd'] == 180
        assert scope_remaining(ledger.budget_evidence()) == 0
        with pytest.raises(LLMBudgetError, match='inherited sub-allocation'):
            reserve(ledger, 'd', tokens=1)
        assert ledger.receipt()['totals']['attempted_calls'] == 3
    with CampaignLedger(binding, scope_id='judging') as ledger:
        assert ledger.scope_budget_summary()['allocations'][0]['charged_cost_microusd'] == 0
        reserve(ledger, 'e')
        assert ledger.receipt()['totals']['charged_cost_microusd'] == 240


def test_source_tail_cost_and_all_ancestor_limits_survive_another_continuation(tmp_path):
    from edara.agent.effective_budget import scope_remaining, EVIDENCE, EVIDENCE_V2
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(max_cost=500),
                                  scope_limits_microusd={'root': 240, 'prefix-child': 120})
    with CampaignLedger(binding, scope_id='root') as ledger:
        reserve(ledger, 'a')
    with CampaignLedger(binding, scope_id='prefix-child', ancestor_scopes=('root',)) as ledger:
        reserve(ledger, 'b')
        successor = claim(ledger, tmp_path / 'successor')['successor_scope']
    with CampaignLedger(binding, scope_id=successor, ancestor_scopes=('root', 'prefix-child')) as ledger:
        allocations = {a['owner_scope']: a for a in ledger.scope_budget_summary()['allocations']}
        assert allocations['root']['charged_cost_microusd'] == 120
        assert allocations['prefix-child']['charged_cost_microusd'] == 60
        reserve(ledger, 'c')
        second = claim(ledger, tmp_path / 'second', source_head=dict(HEAD, sequence=30))['successor_scope']
    with CampaignLedger(binding, scope_id=second, ancestor_scopes=('root', 'prefix-child', successor)) as ledger:
        allocations = {a['owner_scope']: a for a in ledger.scope_budget_summary()['allocations']}
        assert allocations['root']['charged_cost_microusd'] == 180
        assert allocations['prefix-child']['charged_cost_microusd'] == 120
        evidence = ledger.budget_evidence()
        assert evidence['schema_version'] == EVIDENCE_V2
        assert scope_remaining(evidence) == 0
        # Old captures retain their historical scope-only interpretation.
        legacy = dict(evidence, schema_version=EVIDENCE)
        legacy.pop('ancestor_scopes')
        legacy.pop('ownership_claims')
        assert scope_remaining(legacy) is None
        with pytest.raises(LLMBudgetError):
            reserve(ledger, 'd', tokens=1)


def test_transferred_owner_cannot_reserve_an_already_bound_request(tmp_path):
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        ledger.bind_request('a', 'a' * 64)
        claim(ledger, tmp_path / 'successor')
        with pytest.raises(StateStoreError, match='transferred ownership'):
            ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=40, output_token_limit=10)
        assert ledger.receipt()['totals']['attempted_calls'] == 0


@pytest.mark.parametrize('head', [dict(HEAD, sequence=1), dict(HEAD, run_id='other-run')])
def test_invalid_successor_claim_is_rejected_before_writing_campaign(tmp_path, head):
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        original = claim(ledger, tmp_path / 'successor')
    with CampaignLedger(binding, scope_id=original['successor_scope']) as ledger:
        before = ledger.repair_claims()
        with pytest.raises(StateStoreError, match='predecessor'):
            claim(ledger, tmp_path / 'invalid', source_head=head)
        assert ledger.repair_claims() == before
        ledger.assert_repair_owner(original['successor_scope'])
        assert not (tmp_path / 'invalid').exists()


def test_malformed_initial_claim_does_not_poison_campaign(tmp_path):
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='original') as ledger:
        with pytest.raises(StateStoreError, match='identity'):
            claim(ledger, tmp_path / 'invalid', lineage_id='bad')
        assert ledger.repair_claims() == []


def test_unbound_crash_reservation_remains_conservative_and_report_is_read_only(tmp_path):
    binding = create_usd_campaign(tmp_path / 'campaign', policy=_policy(),
                                  scope_limits_microusd={'original': 60})
    with CampaignLedger(binding, scope_id='original') as ledger:
        saved = reserve(ledger, 'a')
        ledger.retain_uncertain(saved, 'crash_before_binding')
        reservation_id = ledger.attempt_record(saved)['reservation_id']
        # Simulate precisely the crash window between reserve and binding.
        (Path(binding['directory']) / 'bindings' / 'research' / (reservation_id + '.json')).unlink()
        before = ledger.receipt()
        assert ledger.scope_budget_summary()['allocations'][0]['charged_cost_microusd'] == 60
        assert ledger.receipt() == before
        with pytest.raises(LLMBudgetError):
            reserve(ledger, 'b', tokens=1)
