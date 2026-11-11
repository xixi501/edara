"""Deterministic Portfolio-stage obligations; the model supplies content only."""
from __future__ import annotations

DEFAULT_DIRECTIONS = 3
DEFAULT_REPAIRS = 1


def _candidates(portfolio):
    return list(portfolio.get("candidates") or ())


def next_program_obligation(view):
    """Return the one program-owned next step, or None outside the Portfolio stage."""
    portfolio = view.get("idea_portfolio") or {}
    if (
        not portfolio
        or portfolio.get("selected_portfolio_valid")
        or portfolio.get("portfolio_exhausted")
    ):
        return None
    active_ids = set((view.get("research_tree") or {}).get("active_version_ids") or ())
    candidates = sorted(
        _candidates(portfolio),
        key=lambda item: (0 if item.get("version_id") in active_ids else 1),
    )
    repairs = set(portfolio.get("repairs_remaining") or ())
    pending = [item for item in candidates if not item.get("review_completed")]
    if pending:
        item = pending[0]
        return {
            "action": "review_version",
            "target": item["version_id"],
            "reason": "program: finish the open direction Review before adding or selecting",
        }
    for item in candidates:
        if item.get("qualification") == "ineligible" and item["version_id"] in repairs:
            return {
                "action": "author_artifact",
                "target": item["version_id"],
                "reason": "program: use the one recorded repair before closing the direction",
            }
    directions = int(
        portfolio.get("direction_target")
        or portfolio.get("candidate_max")
        or view.get("idea_candidate_max")
        or DEFAULT_DIRECTIONS
    )
    if len(candidates) < directions:
        return {
            "action": "author_artifact",
            "target": None,
            "reason": "program: create the next distinct direction; the operator schema prevents duplicates",
        }
    if portfolio.get("selection_ready") and portfolio.get("winner_version_id"):
        return {
            "action": "select_candidate",
            "target": portfolio["winner_version_id"],
            "reason": "program: apply the deterministic trusted frontier",
        }
    if portfolio.get("review_ready") and not portfolio.get("portfolio_id"):
        return {
            "action": "review_portfolio",
            "target": None,
            "reason": "program: every direction is frozen; compare them once",
        }
    return None
