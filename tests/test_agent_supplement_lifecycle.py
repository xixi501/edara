import pytest

from edara.agent.supplement_lifecycle import (
    can_close_gap,
    downstream_recompute_required,
    gap_status_after_attempt,
    fulltext_status,
    promotion_scope,
    transition_state,
)
from edara.errors import ArtifactValidationError


def test_metadata_and_evidence_promotion_rules():
    assert promotion_scope({"verdict": "accepted", "access_locations": []}, requested="triage") == "triage"
    assert promotion_scope({"verdict": "support_only"}, requested="evidence") == "proxy"
    with pytest.raises(ArtifactValidationError):
        promotion_scope({"verdict": "accepted", "access_locations": []}, requested="evidence")
    assert promotion_scope(
        {"verdict": "accepted", "access_locations": [{"location_type": "arxiv_pdf"}]},
        requested="evidence",
    ) == "evidence"


def test_failure_states_and_gap_closure_are_bounded():
    assert gap_status_after_attempt(candidate_count=0, unavailable_count=1) == "inconclusive_provider"
    assert gap_status_after_attempt(candidate_count=0, unavailable_count=0) == "no_seed_found"
    assert not can_close_gap("evidence_reviewed", atoms_reviewed=False, relations_reviewed=True)
    assert can_close_gap("evidence_reviewed", atoms_reviewed=True, relations_reviewed=True)
    assert downstream_recompute_required(old_gap_status="no_seed_found", new_gap_status="evidence_reviewed")


def test_state_transitions_are_append_only_and_fulltext_is_explicit():
    initial = {
        "gap_id": "gap-1",
        "request_sha256": "a" * 64,
        "candidate_ids": ["paper-1"],
        "evidence_candidate_ids": ["paper-1"],
    }
    pending = transition_state(initial, status="evidence_pending")
    reviewed = transition_state(pending, status="evidence_reviewed")
    assert pending["state_id"] != reviewed["state_id"]
    assert reviewed["request_sha256"] == initial["request_sha256"]
    assert fulltext_status(
        evidence_candidate_ids=["paper-1"],
        acquired_candidate_ids=[],
        attempted_candidate_ids=["paper-1"],
    ) == ("partial_fulltext_unavailable", "fulltext_unavailable")
    assert fulltext_status(
        evidence_candidate_ids=["paper-1"],
        acquired_candidate_ids=["paper-1"],
        attempted_candidate_ids=["paper-1"],
    ) == ("evidence_pending", None)
