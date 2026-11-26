"""Versioned review rules shared by services, execution and presentation.

An absent selector deliberately means the historical policy. New workspaces and
explicit transitions adopt the lighter policy through a journaled command.
"""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from .store import has_table

LEGACY_POLICY = "research-stage/v1"
LIGHT_POLICY = "research-stage/light-v1"
PLAN_POLICY = "research-stage/light-plan-v1"
POLICIES = (LEGACY_POLICY, LIGHT_POLICY, PLAN_POLICY)
META_KEY = "research_review_policy"
DESIGN_STAGES = {"idea", "method", "proposal"}


def is_light(version):
    return version in {LIGHT_POLICY, PLAN_POLICY}


def active_policy(conn):
    from ..policy import research_rounds
    if research_rounds.active_id(conn) is not None:
        selected = research_rounds.get(conn,research_rounds.scope_id(conn))
        version = (selected.get('review_policy_version') if selected else
                   research_rounds.list_rounds(conn)[0].get('previous_review_policy_version'))
        if version is not None:
            if version not in POLICIES:
                raise FrameworkError('review_policy_invalid','Unknown frozen round review policy')
            return version
    if not has_table(conn, "meta"):
        return LEGACY_POLICY
    row = conn.execute("SELECT value FROM meta WHERE key=?", (META_KEY,)).fetchone()
    version = row[0] if row else LEGACY_POLICY
    if version not in POLICIES:
        raise FrameworkError("review_policy_invalid", "Unknown frozen research review policy")
    return version


def reviewer_count(stage, version=LEGACY_POLICY):
    if version not in POLICIES:
        raise FrameworkError("review_policy_invalid", "Unknown research review policy")
    return 1 if (is_light(version) and stage in {"idea", "method"}
                 or version == PLAN_POLICY and stage == "experiment_plan") else 3


def reviewer_family(reviewer):
    if isinstance(reviewer, dict):
        return reviewer.get("model_family")
    return getattr(reviewer, "model_family", None)


def normalize_model_family(family) -> str:
    return family.strip().casefold() if isinstance(family, str) else ""


def select_reviewers(reviewers, required: int, *, author_family: str | None = None,
                     require_cross_family: bool = True, live: bool = False):
    """Select reviewers, enforcing cross-family independence across all policies and stages."""
    pool = list(reviewers or [])
    norm_author = normalize_model_family(author_family)
    if require_cross_family and live and not norm_author:
        raise FrameworkError(
            "review_independence",
            "Author model family is required in live mode to enforce cross-family review",
        )
    if not pool or not required:
        return pool
    if norm_author:
        different = [
            item for item in pool
            if (fam := normalize_model_family(reviewer_family(item))) and fam != norm_author
        ]
        if require_cross_family and not different:
            raise FrameworkError(
                "review_independence",
                "At least one reviewer from a different model family than the author is required",
            )
        if len(different) >= required:
            return different[:required]
        same = [item for item in pool if item not in different]
        return [*different, *same][:required]
    return pool[:required]


def stage_policy(stage, version=LEGACY_POLICY):
    if version not in POLICIES:
        raise FrameworkError("review_policy_invalid", "Unknown research review policy")
    # Plan-only adoption must not rebind the completed upstream design reviews.
    effective = (LIGHT_POLICY if version == PLAN_POLICY else version) if stage in DESIGN_STAGES else (
        PLAN_POLICY if version == PLAN_POLICY and stage == "experiment_plan" else LEGACY_POLICY)
    return {"policy_version": effective,
            "required_reviewers": reviewer_count(stage, effective),
            "auto_arbitrate": not is_light(effective),
            "completion_target": "plan_reviewed" if effective == PLAN_POLICY else (
                "proposal_reviewed" if is_light(effective) else "design_ready")}


def source_conditional_carry(stage, criterion, verdict, packet=None, *, finding=None):
    """Under research-design/v3 (design-repair-routing/v4) at idea stage,
    partial applicability/counterevidence findings with concrete required_changes
    carry forward to method_to_proposal instead of blocking Idea.
    """
    if stage != "idea" or verdict != "partial" or not criterion.startswith("source:"):
        return False
    dimension = criterion.rsplit(":", 1)[-1]
    if dimension not in {"applicability", "counterevidence"}:
        return False
    pkt = packet or {}
    if (pkt.get("design_oversight_protocol") not in {"research-design/v3", "research-design/v4"}
            and pkt.get("review_routing_protocol") != "design-repair-routing/v4"):
        return False
    if finding is not None and not finding.get("required_changes"):
        return False
    return True


def blocking_finding(stage, criterion, verdict, version=LEGACY_POLICY, packet=None, *, finding=None):
    """Classify a recorded judgment, never infer scientific meaning from prose."""
    if verdict == "pass":
        return False
    from .design_oversight import NOVELTY_CRITERION
    if criterion == NOVELTY_CRITERION:
        return verdict == 'misaligned'  # A cited duplicate blocks. Uncertainty limits the claim.
    if criterion.startswith('rubric:'):
        from .rubrics import check_for, blocking
        return blocking(finding or {'verdict':verdict}) if check_for(packet or {}, criterion) else True
    if criterion.startswith('source:'):
        return not (is_light(version) and source_conditional_carry(stage, criterion, verdict, packet, finding=finding))
    from .rubrics import staged
    if staged(packet or {}) and criterion.startswith('requirement:'):
        return True  # A future scientific obligation becomes mandatory when due.
    plan = stage == "experiment_plan" and version == PLAN_POLICY
    if not is_light(version) or stage not in DESIGN_STAGES and not plan:
        return True
    # Model-created obligations remain visible without creating new implicit
    # user instructions. Explicit user requirements are covered by constraints
    # and required RQs; typed user-origin obligations retain their force.
    if criterion.startswith(("requirement:", "review_output:")):
        identity = criterion.split(":", 1)[1]
        return any(item.get("requirement_id") == identity and item.get("origin") == "user"
                   for item in (packet or {}).get("requirements", []))
    if stage == "proposal":
        return True
    if plan and criterion == "experimental_design":
        return True
    if criterion in {"grounding", "alignment", "constraints"} or criterion.startswith("rq:"):
        return True
    if criterion == "consistency":
        return verdict == "misaligned"
    return False
