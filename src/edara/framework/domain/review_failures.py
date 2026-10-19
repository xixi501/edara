"""Explicit dispositions for Proposal review validation failures.

These codes only identify an uncommitted draft eligible for the existing
same-scope feedback protocol. They never admit a submission or refresh a grant.
The validator inventory test requires a decision for newly introduced codes.
"""

CORRECTABLE = frozenset({
    "model_output_truncated",
    "invalid_model_output", "scientific_change_in_format_repair", "unactionable_review",
    "format_repair_ineligible", "format_repair_exhausted", "review_scope", "version_mismatch",
    "condition_coverage", "interaction_coverage", "review_coverage", "incomplete_assessment",
    "incomplete_comparison", "rubric_coverage", "finding_binding", "missing_obligation",
    "incomplete_obligation", "unbound_obligation", "validation_obligation",
    "material_coverage", "missing_evidence_gap", "candidate_blocked", "unreviewed_resolution",
    "invalid_source_screening", "unbound_condition", "interaction_conflict",
    "comparison_coverage", "comparison_scope", "unread_artifact", "unread_source",
    "unreviewed_evidence", "unbound_artifact", "review_resolution_conflict",
})

# Shared validator modules also check author outputs and immutable input state.
# Those failures must not be turned into another Reviewer draw.
INPUT_INTEGRITY = frozenset({"identity_conflict", "artifact_kind", "finding_conflict", "review_conflict",
    "proposal_schema_mismatch", "rubric_binding", "unbound_package", "context_coverage",
    "artifact_delivery", "source_delivery"})

NON_CORRECTABLE = {
    **dict.fromkeys(INPUT_INTEGRITY, "Stored input or program contract integrity"),
    **dict.fromkeys(("unauthorized", "scope_violation", "unbound_source", "unsupported"),
                   "Task authority or delivered response/read binding"),
    **dict.fromkeys(("stale", "stale_dependency", "review_incomplete"),
                   "Frozen input is stale or lacks required independent review"),
    **dict.fromkeys(("condition_transfer", "obligation_transfer", "incomplete_candidate",
                    "incomplete_method", "incomplete_plan", "ineffective_revision",
                    "revision_binding", "revision_scope", "candidate_revision_required",
                    "unselected_candidate"), "Author work, not a Reviewer submission"),
}
