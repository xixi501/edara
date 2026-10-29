"""Shared engineering-failure classification for attempt control and handoff.

The live attempt tool classifies a stopped/paused run from its current control
snapshot.  Predecessor qualification must use the same code classes without
re-running the whole snapshot classifier, so the sets live here rather than in
the operator tool.
"""

from __future__ import annotations

CAPACITY_CODES = frozenset(
    {
        "budget_blocked",
        "budget_exhausted",
        "capacity_admission_required",
        "capacity_override",
        "context_capacity",
        "invalid_capacity_budget",
        "invalid_capacity_policy",
        "model_capacity",
        "model_context_exceeded",
        "model_output_truncated",
        "resource_limit",
    }
)
PROTOCOL_CODES = frozenset(
    {
        "unactionable_review",
        "interaction_coverage",
        "condition_coverage",
        "version_mismatch",
        "review_coverage",
        "finding_binding",
        "rubric_coverage",
        "incomplete_assessment",
        "candidate_id_delivery",
        "contract_violation",
        # Classification permits an audited engineering handoff, not model
        # correction or acceptance of conflicting authority/provenance.
        "identity_conflict",
        "duplicate_id",
        "format_repair_exhausted",
        "format_repair_ineligible",
        "invalid_format",
        "invalid_model_history",
        "invalid_model_output",
        "invalid_model_tool",
        "invalid_operation",
        "invalid_schema",
        "invalid_summary",
        "review_scope",
        "scientific_change_in_format_repair",
        "single_action_protocol_error",
        "uncertain_source",
        "unsupported_model_input",
        "unsupported_model_tool",
        "unsupported_protocol",
    }
)
PROVIDER_CODES = frozenset(
    {
        "blocked_previous_unknown",
        "connection_error",
        "fetch_failed",
        "http_error",
        "outcome_unknown",
        "provider_error",
        "provider_http_error",
        "provider_unavailable",
        "rate_limit",
        "response_model_mismatch",
        "response_size_limit",
        "search_failed",
        "timeout",
    }
)
ENGINEERING_CATEGORIES = frozenset(
    {
        "engineering_protocol",
        "engineering_capacity",
        "engineering_provider",
        "engineering_menu_collapse",
    }
)
SCIENTIFIC_SUBMISSION_CODES = frozenset(
    {
        "revision_scope",
        "unbound_source",
        "unreviewed_evidence",
        "unreviewed_resolution",
        "review_scope",
    }
)


def engineering_failure_category(code: object) -> str | None:
    """Return the engineering category for a saved failure code, if any.

    This intentionally mirrors the ordering in ``_classify_signal``: provider,
    then capacity, then protocol.  Scientific rejection/no-action and unknown
    codes are not engineering categories and therefore are not handoff eligible.
    """

    if not isinstance(code, str):
        return None
    if (
        code in PROVIDER_CODES
        or any(token in code for token in ("provider", "http", "connection", "timeout", "rate_limit"))
    ):
        return "engineering_provider"
    if (
        code in CAPACITY_CODES
        or "capacity" in code
        or "truncated" in code
    ):
        return "engineering_capacity"
    if (
        code in PROTOCOL_CODES
        or any(token in code for token in ("protocol", "format", "schema", "invalid_model"))
    ):
        return "engineering_protocol"
    return None
