"""One scientific problem scope shared by offers, admission and execution."""
from __future__ import annotations

ADMIN_ACTIONS = frozenset({"inspect", "request_user_input"})
TARGETED_ACTIONS = frozenset({"author_artifact", "focus_candidate", "review_version",
                              "review_result", "select_candidate"})


def family_for(view, target):
    if not target:
        return None
    for family in view.get("families") or ():
        if target in (family.get("version_ids") or ()):
            return family.get("family_id")
    return None


def _active_target(view):
    for key in ("active_version_ids",):
        active = (view.get("research_tree") or {}).get(key) or (view.get("research") or {}).get(key) or []
        if len(active) == 1:
            return active[0]
    return None


def problem_scope(action, target, view, *, creates_candidate=False):
    """Return the only problem IDs this action may cite.

    Administrative reads own no problem. A new root Idea may cite any observed
    problem as motivation. Every other action is limited to the topic and the
    target's own scientific family; without a target it uses the decision's
    family, or the single active version.
    """
    if action in ADMIN_ACTIONS:
        return frozenset()
    problems = [item for item in (view.get("problems") or ()) if item.get("problem_id")]
    if creates_candidate and not target:
        return frozenset(item["problem_id"] for item in problems)
    family = (view.get("family_id") if not target else None) or family_for(view, target)
    if not family and not target:
        family = family_for(view, _active_target(view))
    if family:
        return frozenset(item["problem_id"] for item in problems
                         if item.get("family_id") in {family, "topic"})
    return frozenset(item["problem_id"] for item in problems if item.get("family_id") == "topic")


def requires_eligible_parents(action):
    """Portfolio review spans independently ineligible directions."""
    return action not in {"review_portfolio", "compare_candidates"}
