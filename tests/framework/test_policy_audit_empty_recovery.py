"""Explicit representation recovery preserves original audit meaning and hashes."""
from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy.audit import (
    COMPILER, LEGACY_COMPILER, V2_COMPILER, compile_audit, recover_empty_audit,
)
from tests.framework.test_policy_audit_references import admission, observation


PROTOCOLS = (LEGACY_COMPILER, V2_COMPILER, COMPILER)


def inputs(verdict="approve"):
    view = observation()
    view["evidence"] = [{"evidence_id": "evidence-prior", "claim": "An admitted observation has a stated scope.",
                         "status": "admitted"}]
    view["outcomes"] = [{"step_id": "outcome-prior", "problem_ids": ["problem-read"], "research_progress": "proposed"}]
    raw = {"verdict": verdict, "risk": "medium", "reason": "Retain the stated scope while investigating the proposed comparison.",
        "required_changes": ["Keep the observation distinct from a prospective prediction."],
        "prerequisites": [{"condition": "admitted_evidence", "reference": "e1"}],
        "output_requirements": [{"text": "Report the source's constructs and explicit limitations.",
                                 "target_ref": "action_output", "deadline": "action_completion"}],
        "carried_limits": [{"text": "Reassess the applicability of the observation before synthesis.",
                            "target_ref": "p1", "deadline": "before_synthesis"}],
        "progress_assessments": [{"outcome_ref": "o1", "problem_ref": "p1", "judgment": "undetermined",
            "evidence_refs": ["e1"], "reason": "The observation does not verify the new prediction."}]}
    return raw, admission(), view


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("verdict", ["approve", "revise", "reject"])
def test_only_unknown_top_level_nulls_are_recovered_with_original_protocol_and_meaning(protocol, verdict):
    normalized, decision, view = inputs(verdict)
    raw = {"risk_note": None, **deepcopy(normalized), "auxiliary_note": None}
    original_raw, original_view = deepcopy(raw), deepcopy(view)
    expected = compile_audit(normalized, decision, view, protocol=protocol)
    with pytest.raises(ValidationError):
        compile_audit(raw, decision, view, protocol=protocol)
    recovered = recover_empty_audit(raw, decision, view, protocol=protocol)
    assert raw == original_raw and view == original_view
    assert recovered.model_dump(exclude={"compilation"}) == expected.model_dump(exclude={"compilation"})
    assert recovered.verdict == verdict
    assert recovered.compilation == {
        **expected.compilation,
        "raw_sha256": digest(original_raw),
        "representation_recovery": {
            "version": "audit-empty-null/v1",
            "original_raw_sha256": digest(original_raw),
            "normalized_raw_sha256": digest(normalized),
            "removed_fields": ["auxiliary_note", "risk_note"],
        },
    }
    assert recovered.compilation["version"] == protocol
    assert recovered.compilation["raw_sha256"] != expected.compilation["raw_sha256"]
    assert "representation_recovery" not in expected.compilation
    # Explicit recovery does not change the strict compiler or mutate its input.
    with pytest.raises(ValidationError):
        compile_audit(raw, decision, view, protocol=protocol)


@pytest.mark.parametrize("extra", [False, 0, "", "nonempty", [], {}, [None], {"note": None}])
def test_unknown_non_null_values_are_never_deleted_even_when_false_or_empty(extra):
    normalized, decision, view = inputs()
    raw = {**normalized, "risk_note": None, "unsupported": extra}
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        recover_empty_audit(raw, decision, view, protocol=V2_COMPILER)
    assert failure.value.code == "audit_empty_recovery_invalid"
    assert raw == before


@pytest.mark.parametrize("raw", [None, [], "{}", {}, {0: None}])
def test_recovery_requires_a_json_object_with_at_least_one_unknown_null_field(raw):
    _, decision, view = inputs()
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        recover_empty_audit(raw, decision, view, protocol=V2_COMPILER)
    assert failure.value.code == "audit_empty_recovery_invalid" and raw == before


def test_an_already_valid_audit_does_not_receive_a_recovery_receipt():
    raw, decision, view = inputs()
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        recover_empty_audit(raw, decision, view, protocol=COMPILER)
    assert failure.value.code == "audit_empty_recovery_invalid" and raw == before
    assert "representation_recovery" not in compile_audit(raw, decision, view).compilation


@pytest.mark.parametrize("known", ["risk", "required_changes"])
def test_declared_null_fields_are_not_deleted_or_replaced_by_defaults(known):
    raw, decision, view = inputs()
    raw.update({known: None, "risk_note": None})
    before = deepcopy(raw)
    with pytest.raises(ValidationError):
        recover_empty_audit(raw, decision, view, protocol=V2_COMPILER)
    assert raw == before and raw[known] is None


def test_nested_unknown_nulls_are_not_removed():
    raw, decision, view = inputs()
    raw["risk_note"] = None
    raw["output_requirements"][0]["nested_note"] = None
    before = deepcopy(raw)
    with pytest.raises(ValidationError):
        recover_empty_audit(raw, decision, view, protocol=V2_COMPILER)
    assert raw == before


def test_declared_empty_groups_remain_part_of_the_normalized_raw_identity():
    normalized, decision, view = inputs()
    for key in ("required_changes", "prerequisites", "progress_assessments"):
        normalized[key] = []
    raw = {**deepcopy(normalized), "risk_note": None}
    recovered = recover_empty_audit(raw, decision, view, protocol=COMPILER)
    assert recovered.compilation["representation_recovery"]["removed_fields"] == ["risk_note"]
    assert recovered.compilation["representation_recovery"]["normalized_raw_sha256"] == digest(normalized)
    assert raw["required_changes"] == raw["prerequisites"] == raw["progress_assessments"] == []


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_representation_recovery_never_repairs_a_scientific_reference_error(protocol):
    raw, decision, view = inputs()
    raw["risk_note"] = None
    raw["prerequisites"][0]["reference"] = "r1"
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        recover_empty_audit(raw, decision, view, protocol=protocol)
    assert failure.value.code == "audit_reference_invalid" and raw == before


def test_recovery_does_not_substitute_the_current_protocol_for_an_unknown_one():
    raw, decision, view = inputs()
    raw["risk_note"] = None
    with pytest.raises(FrameworkError) as failure:
        recover_empty_audit(raw, decision, view, protocol="unknown-audit/v9")
    assert failure.value.code == "audit_protocol_invalid"
