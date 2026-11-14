import json
import sqlite3
from pathlib import Path

import pytest

from edara.framework.policy.budget_stage import closing_reserve, search_allowance, search_budget_blocked
from edara.framework.policy.offers import offers_from_view

STAGING = Path(__file__).resolve().parents[4] / "staging" / "02_active_probes"


def _observation():
    matches = sorted((STAGING / "idea-portfolio-probe-ib-f86-20261110-r12").glob("run/*/topics/*/research.db"))
    if len(matches) != 1:
        pytest.skip("frozen r12 database is unavailable")
    with sqlite3.connect(matches[0]) as conn:
        rows = [json.loads(value) for (value,) in conn.execute(
            "SELECT observation_json FROM policy_steps WHERE observation_json IS NOT NULL ORDER BY step")]
    return next(item for item in rows if any(
        target.get("atom_id") for target in item.get("atom_evidence_targets", [])))


def test_closing_reserve_starts_at_the_seven_dollar_cap():
    assert closing_reserve({"limit_microusd": 7_000_000}) == 2_500_000
    assert closing_reserve({"limit_microusd": 3_350_000}) == 0
    assert closing_reserve({"limit_microusd": 100_000}) == 0


def test_search_cannot_spend_the_closing_reserve():
    budget = {"limit_microusd": 7_000_000, "available_microusd": 2_400_000}
    assert search_allowance(budget) == 0
    assert search_budget_blocked(budget) is True
    budget["available_microusd"] = 4_000_000
    assert search_allowance(budget) == 1_500_000
    assert search_budget_blocked(budget) is False


def test_enabled_seek_offers_disappear_when_only_the_reserve_remains():
    observation = _observation()
    observation["budget"] = {**observation.get("budget", {}), "limit_microusd": 7_000_000,
                             "available_microusd": 2_400_000}
    offers = offers_from_view(observation)
    seeks = [offer for offer in offers if offer.action == "seek_evidence"]
    assert seeks
    assert all(not offer.enabled for offer in seeks)
    assert all("closing_reserve_protected" in offer.blocking_reasons for offer in seeks)


def test_atom_batch_is_capped_to_the_search_allowance():
    observation = _observation()
    # This unit isolates the budget cap; Portfolio menu locking is covered by
    # test_policy_liveness.
    observation.pop("idea_portfolio", None)
    observation["budget"] = {**observation.get("budget", {}), "limit_microusd": 7_000_000,
                             "available_microusd": 3_600_000}
    offers = offers_from_view(observation)
    batch = next(offer for offer in offers if offer.operation == "atom_evidence_batch" and offer.enabled)
    assert len(batch.parameters["targets"]) <= 2


def test_historical_remaining_microusd_keeps_search_allowance_without_available_key():
    assert search_allowance({"remaining_microusd": 100_000}) == 100_000
    assert search_budget_blocked({"remaining_microusd": 100_000}) is False
    assert search_allowance({"available_microusd": 0, "remaining_microusd": 100_000}) == 0
