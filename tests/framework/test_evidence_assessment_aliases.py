import json

import pytest
from pydantic import ValidationError

from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.policy.actions import (
    EvidenceAssessmentWire,
    _assessment_aliases,
    _assessment_wire_packet,
    _normalize_assessment_aliases,
)


def test_evidence_assessment_wire_uses_stable_short_references():
    packet = {
        "task": {
            "problem_ids": [
                "problem-" + "a" * 80,
                "problem-" + "b" * 80,
            ]
        },
        "problems": [
            {"problem_id": "problem-" + "a" * 80, "criterion": "first"},
            {"problem_id": "problem-" + "b" * 80, "criterion": "second"},
        ],
        "evidence": [
            {"evidence_id": "ev-" + "1" * 24, "claim": "first source"},
            {"evidence_id": "ev-" + "2" * 24, "claim": "second source"},
        ],
    }

    problem_refs, evidence_refs = _assessment_aliases(packet)
    wire_packet = _assessment_wire_packet(packet, problem_refs, evidence_refs)

    assert problem_refs == {
        "p1": "problem-" + "a" * 80,
        "p2": "problem-" + "b" * 80,
    }
    assert evidence_refs == {
        "e1": "ev-" + "1" * 24,
        "e2": "ev-" + "2" * 24,
    }
    assert [item["problem_ref"] for item in wire_packet["problems"]] == ["p1", "p2"]
    assert [item["evidence_ref"] for item in wire_packet["evidence"]] == ["e1", "e2"]
    assert all("problem_id" not in item for item in wire_packet["problems"])
    assert all("evidence_id" not in item for item in wire_packet["evidence"])
    assert wire_packet["task"]["problem_refs"] == ["p1", "p2"]

    contract = contract_for_call(
        "policy_evidence_assessment",
        json.dumps(wire_packet),
    )
    schema = contract.output_schema
    item = schema["$defs"]["EvidenceAssessmentWireItem"]["properties"]
    assert item["problem_ref"]["enum"] == ["p1", "p2"]
    assert item["evidence_refs"]["items"]["enum"] == ["e1", "e2"]
    assert "problem_id" not in item


def test_legacy_full_ids_are_normalized_but_unknown_or_extra_content_is_rejected():
    long_problem = "problem-" + "a" * 80
    long_evidence = "ev-" + "1" * 24
    problem_refs = {"p1": long_problem}
    evidence_refs = {"e1": long_evidence}
    raw = {
        "assessments": [{
            "problem_id": long_problem,
            "verdict": "supports",
            "evidence_refs": [long_evidence],
            "reason": "The source supports the stated bounded relationship.",
            "limitations": [],
        }]
    }

    normalized = _normalize_assessment_aliases(raw, problem_refs, evidence_refs)
    assert normalized["assessments"][0]["problem_ref"] == "p1"
    assert normalized["assessments"][0]["evidence_refs"] == ["e1"]
    assert EvidenceAssessmentWire.model_validate(normalized)

    normalized["assessments"][0]["note"] = "undeclared field"
    with pytest.raises(ValidationError):
        EvidenceAssessmentWire.model_validate(normalized)
