from __future__ import annotations

import pytest

from edara.agent.research_evidence_contracts import build_evidence_coverage, build_evidence_relation
from edara.agent.research_model_ports import GLMEvidenceReviewer
from edara.errors import ArtifactValidationError


def _atom(atom_id: str = "atom-a") -> dict[str, object]:
    return {
        "atom_id": atom_id,
        "technical_atom": {
            "atom_role": "core_mechanism",
            "condition": "fixed calibration range",
            "mechanism": "blank subtraction removes additive background",
            "expected_effect": "concentration estimate remains valid",
            "source_clause": "blank subtraction supports concentration estimates within a fixed calibration range",
        },
    }


def _statement(statement_sha256: str, text: str = "Blank subtraction supports concentration estimates within a fixed calibration range.") -> dict[str, object]:
    return {
        "artifact_sha256": statement_sha256,
        "candidate_id": "candidate-" + statement_sha256[:6],
        "statement": text,
        "qualifiers": [],
        "exact_quote": text,
    }


def _plan(*needs: str) -> dict[str, object]:
    return {
        "needs": [
            {"atom_id": "atom-a", "need": need, "search_hint": need.replace("_", " ")}
            for need in needs
        ]
    }


def test_a56_shared_statement_is_reviewed_for_each_need() -> None:
    reviewer = GLMEvidenceReviewer(object())
    pairs, messages = reviewer.relation_messages(
        evidence_plan=_plan("boundary_condition", "direct_validation"),
        atom_set={"atoms": [_atom()]},
        statements=[_statement("a" * 64)],
    )

    assert len(pairs) == 2
    assert {(item["requested_need"], item["statement"]["statement_sha256"]) for item in pairs} == {
        ("boundary_condition", "a" * 64),
        ("direct_validation", "a" * 64),
    }
    assert '"requested_need":"direct_validation"' in messages["prompt"]
    assert '"requested_need":"boundary_condition"' in messages["prompt"]


def test_a57_lexical_overlap_without_scientific_support_cannot_be_accepted() -> None:
    fields = dict(
        target_atom_id="atom-a",
        statement_sha256="a" * 64,
        requested_need="direct_validation",
        relation="supports",
        status="accepted",
        quote_location_accurate=True,
        proposition_supported=False,
        condition_mechanism_sufficient=True,
        cross_sentence_complete=True,
        reason_code="proposition_not_supported",
        reviewer_identity={
            "adapter_id": "reviewer",
            "model_id": "model",
            "provider_endpoint_id": "endpoint",
        },
        reviewer_receipt_sha256="b" * 64,
    )
    with pytest.raises(ArtifactValidationError, match="Accepted EvidenceRelation"):
        build_evidence_relation(**fields)

    insufficient = build_evidence_relation(
        **{**fields, "relation": "insufficient", "status": "insufficient"}
    )
    assert insufficient["status"] == "insufficient"


def test_a58_pair_count_is_bounded_and_shared_statement_has_distinct_pair_ids() -> None:
    reviewer = GLMEvidenceReviewer(object())
    needs = ("boundary_condition", "direct_validation", "conflict_failure")
    statements = [_statement(chr(ord("a") + index) * 64) for index in range(5)]
    pairs, _ = reviewer.relation_messages(
        evidence_plan=_plan(*needs),
        atom_set={"atoms": [_atom()]},
        statements=statements,
    )
    identities = {
        (item["target_atom"]["atom_id"], item["statement"]["statement_sha256"], item["requested_need"])
        for item in pairs
    }
    assert len(pairs) <= 3 * len(needs)
    assert len(identities) == len(pairs)
    assert sum(item["statement"]["statement_sha256"] == "a" * 64 for item in pairs) == len(needs)


@pytest.mark.parametrize("failed_check", [
    "quote_location_accurate",
    "proposition_supported",
    "condition_mechanism_sufficient",
    "cross_sentence_complete",
])
def test_a59_each_relation_check_is_independently_required(failed_check: str) -> None:
    checks = {
        "quote_location_accurate": True,
        "proposition_supported": True,
        "condition_mechanism_sufficient": True,
        "cross_sentence_complete": True,
    }
    checks[failed_check] = False
    relation = build_evidence_relation(
        target_atom_id="atom-a",
        statement_sha256="a" * 64,
        requested_need="direct_validation",
        relation="insufficient",
        status="insufficient",
        **checks,
        reason_code="check_failed",
        reviewer_identity={
            "adapter_id": "reviewer",
            "model_id": "model",
            "provider_endpoint_id": "endpoint",
        },
        reviewer_receipt_sha256="b" * 64,
    )
    assert relation[failed_check] is False


def test_pairing_is_invariant_to_input_order() -> None:
    reviewer = GLMEvidenceReviewer(object())
    plan = _plan("boundary_condition", "direct_validation")
    atoms = {"atoms": [_atom()]}
    statements = [_statement("a" * 64), _statement("b" * 64, "A fixed calibration range bounds the estimate.")]
    first, _ = reviewer.relation_messages(
        evidence_plan=plan, atom_set=atoms, statements=statements
    )
    second, _ = reviewer.relation_messages(
        evidence_plan={"needs": list(reversed(plan["needs"]))},
        atom_set={"atoms": list(reversed(atoms["atoms"]))},
        statements=list(reversed(statements)),
    )
    identity = lambda rows: [
        (item["target_atom"]["atom_id"], item["statement"]["statement_sha256"], item["requested_need"])
        for item in rows
    ]
    assert identity(first) == identity(second)


def test_coverage_is_keyed_by_atom_and_need_when_one_need_is_insufficient() -> None:
    coverage = build_evidence_coverage(
        graph_sha256="c" * 64,
        items=[{
            "atom_id": "atom-a",
            "required_relations": ["boundary_condition", "direct_validation"],
            "accepted_relations": ["supports"],
            "complete": False,
        }],
        open_gap_sha256=["d" * 64],
    )
    assert coverage["items"][0]["accepted_relations"] == ["supports"]
    assert coverage["items"][0]["required_relations"] == ["boundary_condition", "direct_validation"]
    assert coverage["items"][0]["complete"] is False


def test_v2_pair_identity_differs_from_legacy_global_statement_consumption() -> None:
    reviewer = GLMEvidenceReviewer(object())
    pairs, _ = reviewer.relation_messages(
        evidence_plan=_plan("boundary_condition", "direct_validation"),
        atom_set={"atoms": [_atom()]},
        statements=[_statement("a" * 64)],
    )
    assert len(pairs) == 2
    assert {item["requested_need"] for item in pairs} == {"boundary_condition", "direct_validation"}
