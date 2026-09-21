"""Deterministic rules for promoting supplemental literature."""
from __future__ import annotations

from typing import Iterable, Mapping

from edara.errors import ArtifactValidationError


TERMINAL_FAILURES = frozenset(
    {
        "inconclusive_provider",
        "no_seed_found",
        "no_relevant_candidate",
        "partial_fulltext_unavailable",
        "plan_error",
    }
)


def promotion_scope(review: Mapping[str, object], *, requested: str) -> str:
    """Return the only scope a screened candidate may receive.

    Metadata and triage records remain outside the evidence graph.  A source
    bound promotion requires an accepted screening verdict and an available
    full-text route; support-only material is explicitly proxy-scoped.
    """
    verdict = str(review.get("verdict", ""))
    if requested == "triage" or verdict == "rejected":
        return "triage"
    if verdict == "support_only":
        return "proxy"
    if verdict == "accepted" and requested == "evidence":
        locations = review.get("access_locations")
        if not isinstance(locations, list) or not locations:
            raise ArtifactValidationError("Evidence promotion requires a full-text route.")
        return "evidence"
    if requested == "identity":
        return "identity"
    raise ArtifactValidationError("Supplemental candidate cannot be promoted.")


def gap_status_after_attempt(*, candidate_count: int, unavailable_count: int) -> str:
    if candidate_count > 0:
        return "candidates_found"
    if unavailable_count > 0:
        return "inconclusive_provider"
    return "no_seed_found"


def can_close_gap(status: str, *, atoms_reviewed: bool, relations_reviewed: bool) -> bool:
    return status == "evidence_reviewed" and atoms_reviewed and relations_reviewed


def downstream_recompute_required(*, old_gap_status: str, new_gap_status: str) -> bool:
    """Only a scientific status change invalidates dependent downstream nodes."""
    return old_gap_status != new_gap_status and (
        old_gap_status in TERMINAL_FAILURES
        or new_gap_status in TERMINAL_FAILURES
        or new_gap_status in {"evidence_reviewed", "closed"}
    )


def transition_state(
    state: Mapping[str, object],
    *,
    status: str,
    candidate_ids: Iterable[str] | None = None,
    evidence_candidate_ids: Iterable[str] | None = None,
    failure_class: str | None = None,
) -> dict[str, object]:
    """Return an append-only state transition without changing its identity.

    The caller persists the returned object as a new artifact.  Keeping the
    request and gap bindings unchanged makes resume idempotent and lets a
    reviewer compare every state revision without mutating the old graph.
    """
    from .research_evidence_contracts import build_supplement_retrieval_state

    candidates = list(state.get("candidate_ids", [])) if candidate_ids is None else list(candidate_ids)
    evidence = (
        list(state.get("evidence_candidate_ids", []))
        if evidence_candidate_ids is None
        else list(evidence_candidate_ids)
    )
    failure = failure_class
    if status in TERMINAL_FAILURES and failure is None:
        failure = status
    if status not in TERMINAL_FAILURES:
        failure = None
    return build_supplement_retrieval_state(
        gap_id=str(state["gap_id"]),
        request_sha256=str(state["request_sha256"]),
        status=status,
        candidate_ids=sorted(set(str(item) for item in candidates)),
        evidence_candidate_ids=sorted(set(str(item) for item in evidence)),
        failure_class=failure,
    )


def fulltext_status(
    *,
    evidence_candidate_ids: Iterable[str],
    acquired_candidate_ids: Iterable[str],
    attempted_candidate_ids: Iterable[str],
) -> tuple[str, str | None]:
    """Classify bounded full-text acquisition for a supplement."""
    required = set(str(item) for item in evidence_candidate_ids)
    acquired = set(str(item) for item in acquired_candidate_ids)
    attempted = set(str(item) for item in attempted_candidate_ids)
    if required and required <= acquired:
        return "evidence_pending", None
    if required & attempted or required:
        return "partial_fulltext_unavailable", "fulltext_unavailable"
    return "no_relevant_candidate", "no_relevant_candidate"


def latest_state(workspace):
    """Find the current supplement state from the committed artifact view."""
    store = getattr(workspace, "store", None)
    if store is None:
        return None, None
    found = []
    for _, ref in store.view().references("research_artifacts"):
        try:
            value = store.read_object(ref)
        except Exception:
            continue
        if isinstance(value, dict) and value.get("schema_version") == "edara.supplement-retrieval-state/v1":
            found.append((ref.sha256, value))
    return found[-1] if found else (None, None)


def advance_state(workspace, *, status: str, candidate_ids=None,
                  evidence_candidate_ids=None, failure_class=None):
    """Persist one immutable state revision when a supplement is active."""
    from .research_evidence_contracts import build_supplement_retrieval_state

    previous_sha, previous = latest_state(workspace)
    if previous is None:
        return None
    try:
        request = workspace.read_json(str(previous["request_sha256"]))
        if request.get("usage_scope") != "evidence" and status in {
            "evidence_pending", "evidence_reviewed", "closed"
        }:
            return None
    except Exception:
        return None
    state = build_supplement_retrieval_state(
        gap_id=str(previous["gap_id"]),
        request_sha256=str(previous["request_sha256"]),
        status=status,
        candidate_ids=previous["candidate_ids"] if candidate_ids is None else candidate_ids,
        evidence_candidate_ids=(previous["evidence_candidate_ids"]
                                if evidence_candidate_ids is None else evidence_candidate_ids),
        failure_class=failure_class,
    )
    return workspace.write_json(state)["sha256"]
