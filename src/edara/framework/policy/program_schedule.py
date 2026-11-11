"""Deterministic Portfolio-stage obligations; the model supplies content only."""
from __future__ import annotations

DEFAULT_DIRECTIONS = 3
DEFAULT_REPAIRS = 1


def _candidates(portfolio):
    return list(portfolio.get("candidates") or ())


def next_program_obligation(view):
    """Return the one program-owned next step, or None outside the Portfolio stage.

    The result names the action and target; it never contains scientific
    content. Content-producing actions (create/revise idea) still go to the
    model, but their timing and target are decided here.
    """
    portfolio = view.get("idea_portfolio") or {}
    if not portfolio or portfolio.get("portfolio_id"):
        return None
    candidates = _candidates(portfolio)
    repairs = portfolio.get("repairs_remaining") or []
    pending = [item for item in candidates if not item.get("review_completed")]
    if pending:
        item = pending[-1]
        return {"action": "review_version", "target": item["version_id"],
                "reason": "program: finish the open direction Review before adding or selecting"}
    for item in candidates:
        if item.get("qualification") == "ineligible" and item["version_id"] in repairs:
            return {"action": "author_artifact", "target": item["version_id"],
                    "reason": "program: use the one recorded repair before closing the direction"}
    directions = int(portfolio.get("candidate_max") or view.get("idea_candidate_max") or DEFAULT_DIRECTIONS)
    if len(candidates) < directions:
        return {"action": "author_artifact", "target": None,
                "reason": "program: create the next distinct direction; the operator schema prevents duplicates"}
    if not portfolio.get("review_ready"):
        return None
    if not portfolio.get("portfolio_id"):
        return {"action": "review_portfolio", "target": None,
                "reason": "program: every direction is frozen; compare them once"}
    if portfolio.get("selection_ready") and not portfolio.get("winner_version_id"):
        return {"action": "select_candidate", "target": None,
                "reason": "program: apply the deterministic trusted frontier"}
    return None
