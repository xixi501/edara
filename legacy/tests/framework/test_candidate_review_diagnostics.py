"""Structural feedback does not author reviews or change correction grants."""
from copy import deepcopy

import pytest

from edara.framework.design.review_structure import structural_diagnostics, location_exists
from edara.framework.design.rules import validate_assessment
from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.material_coverage import review_checklist
from test_proposal_rules import candidate, assessment


def one_material():
    record = candidate()
    record["data"]["material_uses"] = record["data"]["material_uses"][:1]
    record["bound_materials"] = record["bound_materials"][:1]
    return record


@pytest.mark.parametrize("count", [1, 2])
def test_exact_pair_checklist_and_admission(count):
    record = one_material() if count == 1 else candidate()
    draft = assessment(record, interaction="supported").model_dump(mode="json")
    validate_assessment(record, draft)
    checklist = review_checklist([record], [], "check_candidate")["candidates"][0]
    assert checklist["material_count"] == count
    assert checklist["interaction_count"] == len(checklist["ordered_pairs"]) == count * (count - 1)
    assert "/material_uses/0/claim" in checklist["finding_data_paths"]
    assert not any("bound_materials" in p for p in checklist["finding_data_paths"])
    if count == 1:
        assert draft["interactions"] == []
        draft["interactions"] = [{"from_key": "share", "to_key": "share", "judgment": "unknown",
            "reason": "Internal components may interact", "affected_conditions": [], "evidence_ids": []}]
    else:
        draft["interactions"] = [draft["interactions"][0], draft["interactions"][0]]
    with pytest.raises(FrameworkError, match="directed material pair"):
        validate_assessment(record, draft)


def test_collects_independent_errors_without_changing_payload():
    record = one_material()
    body = assessment(record, interaction="supported").model_dump(mode="json")
    body.update(candidate_id="wrong-version", conditions=[], interactions=[{
        "from_key": "share", "to_key": "share", "judgment": "unknown", "reason": "Internal effect",
        "affected_conditions": [], "evidence_ids": []}], findings=[{
        "key": "issue", "artifact_id": record["artifact_id"], "locations": ["bound_materials.0.claim"],
        "reason": "Claim lacks support", "required_change": "Limit the claim"}])
    del body["reason"]
    payload = {"kind": "check_candidate", "text": "Independent review", "assessment": body}
    before = deepcopy(payload)
    errors = structural_diagnostics(payload, [record])
    assert {e["code"] for e in errors} >= {"missing", "version_mismatch", "condition_coverage", "interaction_coverage", "unactionable_review"}
    assert payload == before
    assert location_exists(record, "material_uses.0.claim")
    assert location_exists(record, "/material_uses/0/claim")
    assert not location_exists(record, "bound_materials.0.claim")


def test_missing_pair_identifier_does_not_invent_an_interaction():
    record = candidate()
    body = assessment(record, interaction="supported").model_dump(mode="json")
    del body["interactions"][0]["to_key"]
    errors = structural_diagnostics({"kind": "check_candidate", "text": "Review", "assessment": body}, [record])
    assert any(e["code"] == "missing" and e["path"][-1] == "to_key" for e in errors)
    assert not any(e["code"] == "interaction_coverage" for e in errors)


def test_missing_directed_pair_remains_rejected():
    record = candidate()
    body = assessment(record, interaction="supported").model_dump(mode="json")
    body["interactions"].pop()
    with pytest.raises(FrameworkError, match="directed material pair"):
        validate_assessment(record, body)
    errors = structural_diagnostics({"kind": "check_candidate", "text": "Review", "assessment": body}, [record])
    assert next(e for e in errors if e["code"] == "interaction_coverage")["missing"] == [["infer", "share"]]


def test_opaque_payload_remains_opaque():
    payload = "unparseable model text"
    assert structural_diagnostics(payload, [one_material()])[0]["code"] == "model_type"


def test_screenings_and_receiving_conditions_report_all_independent_defects():
    record = candidate()
    body = assessment(record, interaction="supported").model_dump(mode="json")
    body["material_coverage"] = {"sources": [
        {"source_id": "one", "basis": "read_spans", "span_ids": []},
        {"source_id": "two", "basis": "read_spans", "span_ids": []},
        {"source_id": "three", "basis": "catalog", "span_ids": ["wrong"]}]}
    for item in body["interactions"]:
        item.update(affected_conditions=["Not the receiver's original condition"], judgment="no_interaction")
    payload = {"kind": "check_candidate", "text": "Review", "assessment": body}
    before = deepcopy(payload)
    errors = structural_diagnostics(payload, [record])
    screens = [e for e in errors if e["code"] == "invalid_source_screening"]
    assert [e["path"] for e in screens] == [["assessment", "material_coverage", "sources", i, "span_ids"] for i in range(3)]
    assert len([e for e in errors if e["code"] == "unbound_condition"]) == 2
    assert len([e for e in errors if e["code"] == "interaction_conflict"]) == 2
    assert payload == before
