from __future__ import annotations

from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.validator import validate


def _obs(papers, min_papers=3, sufficient=False):
    return {
        "state": {"papers": papers, "p2_brief": False, "p3_review": None,
                  "pending_supplements": 0, "stale_p3": False},
        "allowed": [{"role": "p2"}],
        "topic_brief": {"min_papers": min_papers, "max_papers": 12},
        "coverage": {"sufficient": sufficient},
        "candidates": [],
        "budget": {"remaining_microusd": 50_000},
    }


def test_p2_requires_min_papers_and_coverage():
    decision = PolicyDecision(action="dispatch", role="p2", budget_microusd=1000, reason="attempt")
    errors = validate(decision, _obs(2, sufficient=True), allow_new_version=False, remaining_microusd=50_000)
    assert any("min_papers" in error for error in errors)
    errors = validate(decision, _obs(3, sufficient=False), allow_new_version=False, remaining_microusd=50_000)
    assert any("coverage" in error for error in errors)
    accepted = decision.model_copy(update={"accept_coverage_gap": True})
    assert validate(accepted, _obs(3, sufficient=False), allow_new_version=False, remaining_microusd=50_000) == []
    assert validate(decision, _obs(3, sufficient=True), allow_new_version=False, remaining_microusd=50_000) == []
