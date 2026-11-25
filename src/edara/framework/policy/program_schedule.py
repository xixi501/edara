"""Deterministic Portfolio-stage obligations; the model supplies content only."""
from __future__ import annotations

DEFAULT_DIRECTIONS = 3
DEFAULT_REPAIRS = 1


def _candidates(portfolio):
    return list(portfolio.get("candidates") or ())


def next_program_obligation(view):
    """Return the one program-owned next step, or None outside the Portfolio stage."""
    portfolio = view.get("idea_portfolio") or {}
    if portfolio.get("protocol") == "candidate-comparison/v2":
        if portfolio.get('selected_candidate_valid'):
            return None
        candidates = _candidates(portfolio)
        if len(candidates) < 2 or portfolio.get("may_create_third_candidate"):
            return {"action": "author_artifact", "target": None, "reason": "program: create the next substantive candidate"}
        if portfolio.get("comparison_ready"):
            return {"action": "compare_candidates", "target": None, "reason": "program: compare before independent Idea Review"}
        if portfolio.get("exhausted"):
            return {"action": "conclude", "target": None, "reason": portfolio["exhaustion_reason"]}
        target = portfolio.get("first_unresolved_version_id")
        if not target or not portfolio.get("comparison_performed"):
            return None
        if target == portfolio.get("selectable_version_id"):
            return {"action": "select_candidate", "target": target, "reason": "program: advance the first independently eligible candidate"}
        tree = view.get("research_tree") or {}
        if tree and target not in tree.get("active_version_ids", []):
            return {"action": "focus_candidate", "target": target, "reason": "program: follow the evidence-bound comparison order"}
        current = next(item for item in candidates if item["version_id"] == target)
        oversight = portfolio.get('config', {}).get('oversight_protocol')
        if oversight == 'research-design/v1' and current.get('novelty_status') == 'unconfirmed':
            return None  # Policy must inspect/search, not repeatedly rewrite an already qualified Idea.
        if oversight == 'research-design/v4':
            grounding = current.get('novelty_grounding') or (portfolio.get('novelty_grounding') or {}).get(target) or {}
            remaining_searches = (portfolio.get('novelty_search_remaining') or {}).get(current.get('lineage_id'), 0)
            need_grounding = (
                not grounding.get('satisfied', True)
                and (current.get('novelty_status') != 'contrast_supported' or int(grounding.get('supplementary_papers', 0)) < 1)
            )
            if need_grounding and remaining_searches > 0:
                return {
                    "action": "seek_evidence",
                    "operation": "novelty_search",
                    "target": target,
                    "lineage_id": current.get("lineage_id"),
                    "reason": "program: execute counterexample novelty search and admit nearest open-PDF work before candidate lock",
                }
        return {"action": "author_artifact" if current.get("review_completed") else "review_version",
                "target": target, "reason": "program: independently review or boundedly revise this candidate"}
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
