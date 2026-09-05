import pytest

from evaluation.arac_proposal_rules import AracEvaluationError, JUDGE_SCHEMA_VERSION, _related_work_title_index, validate_judge_response

def _judge_payload(proposal: str, level: str) -> dict[str, object]:
    if level == "full":
        principle_score, details_score, benchmark_score = 3, 10, 5
        evidence = ["Evidence one."]
        benchmark_evidence = ["Use DatasetA."]
        status = "addressed"
    elif level == "partial":
        principle_score, details_score, benchmark_score = 1.5, 5, 2.5
        evidence = ["Evidence one."]
        benchmark_evidence = ["Use DatasetA."]
        status = "partial"
    else:
        principle_score, details_score, benchmark_score = 0, 0, 0
        evidence = []
        benchmark_evidence = []
        status = "missing"
    return {
        "benchmark_rationality": {
            "deduction_reason": f"{level} benchmark rationale",
            "evidence": benchmark_evidence,
            "score": benchmark_score,
            "selected_benchmarks": ["DatasetA"] if benchmark_score else [],
        },
        "principles": [
            {
                "deduction_reason": f"{level} principle {index}",
                "evidence": evidence,
                "principle_number": index,
                "score": principle_score,
            }
            for index in range(1, 6)
        ],
        "proposal_details": {
            "deduction_reason": f"{level} proposal details",
            "diagnostics": [
                {
                    "dimension": dimension,
                    "evidence": evidence,
                    "reason": f"{level} {dimension}",
                    "status": status,
                }
                for dimension in (
                    "deductive_self_consistency",
                    "formula_symbol_consistency",
                    "pseudocode_text_consistency",
                    "theoretical_superiority",
                )
            ],
            "score": details_score,
        },
        "schema_version": JUDGE_SCHEMA_VERSION,
    }

def test_proposal_diagnostics_are_normalized_only_when_complete_and_unique():
    proposal = "# Proposal\n\nEvidence one.\n\nUse DatasetA.\n"
    payload = _judge_payload(proposal, "full")
    diagnostics = payload["proposal_details"]["diagnostics"]
    payload["proposal_details"]["diagnostics"] = list(reversed(diagnostics))

    normalized = validate_judge_response(payload, proposal)

    assert [item["dimension"] for item in normalized["proposal_details"]["diagnostics"]] == [
        "deductive_self_consistency",
        "formula_symbol_consistency",
        "pseudocode_text_consistency",
        "theoretical_superiority",
    ]

    payload["proposal_details"]["diagnostics"][1]["dimension"] = payload[
        "proposal_details"
    ]["diagnostics"][0]["dimension"]
    with pytest.raises(AracEvaluationError, match="exactly once"):
        validate_judge_response(payload, proposal)

def test_related_work_duplicate_titles_are_collapsed_without_score_inflation():
    titles, duplicate_count = _related_work_title_index(
        {
            "paper_filename": "fixture",
            "reference_count": 3,
            "references": ["Paper Alpha", "paper-alpha", "Paper Beta"],
        }
    )

    assert titles == {"paper alpha": "Paper Alpha", "paper beta": "Paper Beta"}
    assert duplicate_count == 1
