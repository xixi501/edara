"""Typed audit references and exact legacy replay; no model or database calls."""
from __future__ import annotations

from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy.audit import (
    COMPILER, LEGACY_COMPILER, V2_COMPILER, build_audit_packet, compile_audit,
)
from edara.framework.policy.models import PolicyDecision


# Captured from the unchanged v1 builder before introducing the v2 protocol.
V1_PACKET_SHA256 = "d201d235f13b077cd007b6d93847a25eae812ca18b0b7c28f7803ed65a4c55e4"


def observation():
    return {
        "research": {"topic_contract": {"payload": {
            "topic": "Bounded source comparison", "scope_rq_ids": ["rq-1"],
            "questions": [{"rq_id": "rq-1", "question": "Which observation distinguishes the proposed explanations?"}],
            "user_constraints": ["Preserve source limitations."], "exclusion": [],
        }}, "artifacts": []},
        "problems": [{"problem_id": "problem-read", "question": "Determine which source observations support the comparison.",
                      "criterion": "rq:rq-1", "status": "unresolved"}],
        "literature_hits": [{"hit_id": "source-new", "source": "arxiv", "external_id": "fixture-source",
            "title": "A bounded comparison report",
            "abstract": "The reported comparison remains limited to its declared observation units.",
            "url": "https://example.invalid/source", "status": "reference", "admission_status": None,
            "admitted_paper_id": None}],
        "staged_documents": [{"document_sha256": "a" * 64, "title": "A staged comparison report",
            "exists": True, "parsed": False, "processed": False, "evidence_count": 0}],
        "evidence": [], "outcomes": [],
    }


def admission():
    return PolicyDecision(action="admit_evidence", target="source-new", parameters={"hit_id": "source-new"},
        problem_ids=("problem-read",), reason="Read the exact source before judging its evidential scope.",
        proposed_change="Extract the declared comparison and its limitations.",
        expected_information_or_resolution="Determine which observation and scope the source actually reports.",
        command_protocol="research/offers-v2")


def schemas_match_rules(packet):
    rules, schema = packet["reference_rules"], packet["output_schema"]
    prerequisites = {key: values for key, values in rules["prerequisite_refs"].items() if values}
    items = schema["properties"]["prerequisites"]["items"]
    if prerequisites:
        assert {item["properties"]["condition"]["const"]: item["properties"]["reference"]["enum"]
                for item in items["oneOf"]} == prerequisites
    else:
        assert items is False
    for field, key in (("output_requirements", "output_targets"), ("carried_limits", "carried_targets")):
        items = schema["properties"][field]["items"]
        if rules[key]:
            assert {item["properties"]["target_ref"]["const"]: item["properties"]["deadline"]["enum"]
                    for item in items["oneOf"]} == rules[key]
        else:
            assert items is False


@pytest.mark.parametrize("binding", ["source_target", "source_parameter", "upload_parameter"])
def test_v2_source_and_upload_bindings_are_unchanged_in_v3(binding):
    from edara.framework.policy.audit import V3_COMPILER
    view, decision = observation(), admission()
    if binding == "source_parameter":
        decision = decision.model_copy(update={"target": None})
    elif binding == "upload_parameter":
        decision = decision.model_copy(update={"target": None,
            "parameters": {"source": "uploads", "document_sha256": "a" * 64}})
    before = deepcopy(view)
    packet = build_audit_packet(decision, view, protocol=V3_COMPILER)
    alias = "u1" if binding == "upload_parameter" else "r1"
    assert packet["protocol"] == V3_COMPILER == "semantic-policy-audit/v3"
    assert {**packet, "protocol": V2_COMPILER} == build_audit_packet(decision, view, protocol=V2_COMPILER)
    current = build_audit_packet(decision, view, protocol=COMPILER)
    assert current["action"] == packet["action"] and current["reference_rules"] == packet["reference_rules"]
    assert packet["action"]["target_ref"] == alias
    material = packet["references"][alias]["material"]
    if alias == "r1":
        assert packet["references"][alias]["kind"] == "source"
        assert material["abstract"] == view["literature_hits"][0]["abstract"]
        assert material["url"] == view["literature_hits"][0]["url"]
        assert material["status"] == "reference" and material["admission_status"] is None
        assert material["admitted_paper_id"] is None
        assert "material" not in packet["references"]["u1"]
    else:
        assert packet["references"][alias]["kind"] == "upload"
        assert material["exists"] and not material["parsed"] and not material["processed"]
        assert material["evidence_count"] == 0
        assert "material" not in packet["references"]["r1"]
    assert packet["reference_rules"]["prerequisite_refs"]["admitted_evidence"] == []
    assert alias not in packet["reference_rules"]["output_targets"]
    assert alias not in packet["reference_rules"]["carried_targets"]
    schemas_match_rules(packet)
    assert view == before


def test_current_preserves_legal_problem_conditions_and_future_synthesis_limit():
    view, decision = observation(), admission()
    view["evidence"] = [{"evidence_id": "prior-evidence", "claim": "A separate admitted observation has an explicit limitation.",
                         "status": "admitted"}]
    raw = {"verdict": "approve", "reason": "Read the source while preserving the supplied distinctions.",
        "prerequisites": [{"condition": "admitted_evidence", "reference": "e1"}],
        "output_requirements": [{"text": "Report the measured constructs and quote the stated limitations.",
                                 "target_ref": "action_output", "deadline": "action_completion"}],
        "carried_limits": [{"text": "Recheck the source's applicability before using its claims in a synthesis.",
                            "target_ref": "p1", "deadline": "before_synthesis"}]}
    before = deepcopy(raw)
    packet = build_audit_packet(decision, view)
    schemas_match_rules(packet)
    assert packet["reference_rules"]["prerequisite_refs"]["admitted_evidence"] == ["e1"]
    assert "before_synthesis" in packet["reference_rules"]["carried_targets"]["p1"]
    result = compile_audit(raw, decision, view)
    assert result.verdict == "approve"
    assert result.prerequisites == ({"condition": "admitted_evidence", "reference": "prior-evidence"},)
    assert result.output_requirements[0]["target_type"] == "problem"
    assert result.output_requirements[0]["problem_ids"] == ["problem-read"]
    assert result.output_requirements[0]["deadline"] == "action_completion"
    assert result.carried_limits[0]["target_type"] == "problem"
    assert result.carried_limits[0]["deadline"] == "before_synthesis"
    assert "required_by" not in result.carried_limits[0]
    assert result.compilation["version"] == COMPILER
    assert raw == before


def source_r22():
    view = observation()
    view["literature_hits"].extend({"hit_id": f"source-aux-{index:02d}", "title": f"Other source {index}"} for index in range(21))
    return view


@pytest.mark.parametrize("group,condition,code", [
    ("prerequisites", {"condition": "admitted_evidence", "reference": "r22"}, "audit_reference_invalid"),
    ("output_requirements", {"text": "Report the source's actual scope.", "target_ref": "r22", "deadline": "action_completion"}, "audit_target_invalid"),
    ("carried_limits", {"text": "Preserve the source's applicability limit.", "target_ref": "r22", "deadline": "before_synthesis"}, "audit_target_invalid"),
])
def test_current_rejects_source_r22_as_evidence_or_problem_without_dropping_conditions(group, condition, code):
    view, decision = source_r22(), admission()
    packet = build_audit_packet(decision, view)
    assert packet["action"]["target_ref"] == "r22"
    assert packet["references"]["r22"]["kind"] == "source"
    raw = {"verdict": "approve", "reason": "The fixture intentionally supplies a mistyped source reference.", group: [condition]}
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        compile_audit(raw, decision, view)
    assert failure.value.code == code
    assert raw == before
    schemas_match_rules(packet)


def test_current_does_not_expand_problem_scope_to_accept_an_output_condition():
    view, decision = observation(), admission()
    view["problems"].append({"problem_id": "problem-other", "question": "A separate undelegated research question."})
    packet = build_audit_packet(decision, view)
    assert packet["action"]["problem_refs"] == ["p2"]
    assert set(packet["reference_rules"]["output_targets"]) == {"action_output", "p2"}
    assert set(packet["reference_rules"]["carried_targets"]) == {"action_output", "p2"}
    raw = {"verdict": "approve", "reason": "The fixture attempts to bind an undelegated problem.",
           "output_requirements": [{"text": "Resolve the unrelated question.", "target_ref": "p1", "deadline": "action_completion"}]}
    with pytest.raises(FrameworkError) as failure:
        compile_audit(raw, decision, view)
    assert failure.value.code == "audit_target_invalid"


def test_original_v1_mistyped_approval_still_fails_without_semantic_repair():
    raw = {"verdict": "approve", "reason": "Read this source before making a scientific claim.",
           "prerequisites": [{"condition": "admitted_evidence", "reference": "r22"}],
           "carried_limits": [{"text": "Preserve the source's applicability limit.",
                               "target_ref": "r22", "deadline": "before_synthesis"}]}
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        compile_audit(raw, admission(), source_r22(), protocol=LEGACY_COMPILER)
    assert failure.value.code == "audit_reference_invalid"
    assert raw == before


def test_v1_packet_and_compilation_keep_the_pre_v2_frozen_hash():
    view, decision = observation(), admission()
    packet = build_audit_packet(decision, view, protocol=LEGACY_COMPILER)
    assert packet["protocol"] == LEGACY_COMPILER == "semantic-policy-audit/v1"
    assert digest(packet) == V1_PACKET_SHA256
    assert packet["action"]["target_ref"] is None
    assert packet["references"]["r1"] == {"kind": "source", "label": "A bounded comparison report"}
    assert "reference_rules" not in packet
    raw = {"verdict": "approve", "reason": "Read the source without claiming its result is established."}
    compiled = compile_audit(raw, decision, view, protocol=LEGACY_COMPILER)
    assert compiled.compilation == {"version": LEGACY_COMPILER,
        "raw_sha256": "8dd8f074dcf4526f684c615b2df2855c820105ebf5194228ad2fcbf1e94e3e80",
        "packet_sha256": V1_PACKET_SHA256}
    assert digest(build_audit_packet(decision, view)) != V1_PACKET_SHA256


def test_v3_binds_only_the_selected_section_while_v2_retains_its_original_packet():
    view = observation()
    sections = [
        {"section_id": "parsed-paper:abstract", "title": "Unselected abstract metadata", "atomized": True},
        {"section_id": "parsed-paper:methods", "title": "Selected Methods", "atomized": False,
         "text_sha256": "b" * 64},
        {"section_id": "parsed-paper:appendix", "title": "Unselected appendix metadata", "atomized": False},
    ]
    view["source_states"] = [{"paper_id": "parsed-paper", "title": "A parsed comparison report",
                              "parsed": True, "processed": False, "evidence_count": 0, "sections": sections}]
    decision = admission().model_copy(update={"target": "parsed-paper", "parameters": {
        "source": "sections", "paper_id": "parsed-paper", "section_ids": ["parsed-paper:methods"]}})
    before = deepcopy(view)
    legacy = build_audit_packet(decision, view, protocol=V2_COMPILER)
    assert legacy["action"]["target_ref"] is None
    assert legacy["action"]["parameters"]["paper_id"] == "parsed-paper"
    assert "source_target" not in legacy["references"]
    packet = build_audit_packet(decision, view)
    assert packet["action"]["target_ref"] == "source_target"
    assert packet["action"]["parameters"]["paper_id"] == "source_target"
    reference = packet["references"]["source_target"]
    assert reference["kind"] == "source" and reference["label"] == "A parsed comparison report"
    material = reference["material"]
    assert material["paper_id"] == "source_target" and material["parsed"]
    assert material["sections"] == [sections[1]] and material["omitted_section_count"] == 2
    rules = packet["reference_rules"]
    assert rules["prerequisite_refs"]["admitted_evidence"] == []
    assert "source_target" not in rules["output_targets"] and "source_target" not in rules["carried_targets"]
    schemas_match_rules(packet)
    for raw, code in [
        ({"verdict": "approve", "reason": "This fixture supplies the wrong prerequisite type.",
          "prerequisites": [{"condition": "admitted_evidence", "reference": "source_target"}]}, "audit_reference_invalid"),
        ({"verdict": "approve", "reason": "This fixture supplies a source as a future problem target.",
          "carried_limits": [{"text": "Preserve the scope limitation before synthesis.",
                              "target_ref": "source_target", "deadline": "before_synthesis"}]}, "audit_target_invalid"),
    ]:
        original = deepcopy(raw)
        with pytest.raises(FrameworkError) as rejected:
            compile_audit(raw, decision, view)
        assert rejected.value.code == code and raw == original
    assert view == before
    assert build_audit_packet(decision, view, protocol=V2_COMPILER) == legacy
