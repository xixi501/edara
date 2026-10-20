"""Report fixtures react to actual source/status fields, never scenario labels."""
from copy import deepcopy
import json

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.reporting import ReportDraft
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.providers.reporting_fake import ReportFakeModel
from edara.framework.profiles.reporting import REPORT_PROFILES, profile


def package():
    return {"kind": "report_package", "work_kind": "write_report", "snapshot": {
        "run_id": "run", "snapshot_id": "snapshot", "target_ids": ["method"], "manifest_ids": [],
        "source_version": "frozen", "dependencies": [], "view_fingerprints": {"method": "v1"}, "as_of": "now",
        "scientific_states": {"method": {"experiment_status": "not_run", "status": "open_issues"}},
        "basis": [
            {"key": "source", "kind": "span", "target_id": "method", "object_id": "span", "content_hash": "a" * 64,
             "data": {"text": "The effect was reported for independent samples only.", "conditions": ["independent samples"],
                      "review": {"verdict": "accepted"}, "source": {"title": "Bounded source"}}},
            {"key": "method", "kind": "artifact", "target_id": "method", "object_id": "design", "content_hash": "b" * 64,
             "data": {"kind": "method", "content": {"definition": "A paired comparison with an independent baseline."}}},
            {"key": "estimate", "kind": "quantity", "target_id": "method", "object_id": "analysis", "content_hash": "c" * 64,
             "data": {"value": -0.75, "key": "estimate", "unit": "squared_error", "metric": "mse",
                      "verification_status": "verified", "scientific_observation": "negative"}}],
        "disclosures": [{"key": "negative", "target_id": "method", "kind": "negative", "object_ids": ["result"],
                         "text": "Preserve the original negative result."}]}}


def messages(value, *, read=True):
    catalog = deepcopy(value)
    for basis in catalog["snapshot"]["basis"]:
        basis.pop("data")
    output = [HumanMessage(content=json.dumps(catalog))]
    if read:
        output.extend(ToolMessage(content=json.dumps(basis), name="read_quantity" if basis["kind"] == "quantity" else "read_claim_basis",
                                  tool_call_id="read-" + basis["key"]) for basis in value["snapshot"]["basis"])
    return output


def generate(value):
    name, result = ReportFakeModel._report_worker(messages(value))
    assert name == "ReportDraft"
    return ReportDraft.model_validate(result).model_dump(mode="json")


def review(value, content):
    return generate({**value, "work_kind": "review_report", "report_id": "saved-report", "content": content})["review"]


def test_multistep_reading_depends_on_actual_returns_and_numbers_are_placeholders():
    value = package()
    visible = messages(value, read=False)
    assert ReportFakeModel._report_worker(visible) == ("read_claim_basis", {"key": "source"})
    visible.extend(messages(value)[1:3])
    assert ReportFakeModel._report_worker(visible) == ("read_quantity", {"key": "estimate"})
    content = generate(value)["content"]
    assert "{{quantity:estimate}}" in content["claims"][2]["text"]
    assert "-0.75" not in json.dumps(content)
    assert content["claims"][0]["conditions"] == ["independent samples"]
    assert content["claims"][1]["relation"] == "unverified"
    assert "negative" in content["claims"][2]["uncertainty"]
    assert review(value, content)["verdict"] == "accepted"
    changed = deepcopy(value)
    changed["snapshot"]["basis"][2]["data"]["verification_status"] = "mismatch"
    changed["snapshot"]["basis"][2]["data"]["scientific_observation"] = "not_assessable"
    assert generate(changed)["content"]["claims"][2]["relation"] == "unverified"
    assert review(changed, content)["verdict"] == "rejected"


def test_reviewer_preserves_condition_and_rejects_plans_reported_as_results():
    value = package()
    content = generate(value)["content"]
    content["claims"][0]["conditions"] = []
    content["claims"][1]["kind"] = "observation"
    content["claims"][1]["relation"] = "supports"
    result = review(value, content)
    assert result["verdict"] == "rejected"
    assert {item["claim_key"] for item in result["items"] if item["verdict"] == "rejected"} == {"claim_1", "claim_2"}


def test_literal_overlap_and_title_cannot_establish_unsupported_scientific_claim():
    value = package()
    content = generate(value)["content"]
    content["title"] = "Universally proven superior method"
    content["claims"][0]["text"] += " Hence the method works in every population."
    content["disclosure_keys"] = []
    result = review(value, content)
    assert result["verdict"] == "insufficient"
    assert {item["key"] for item in result["findings"]} == {"binding_claim_1", "title_claim", "disclosure_coverage"}


def test_ocr_is_not_certain_and_review_reads_its_own_tools():
    value = package()
    value["snapshot"]["basis"][0]["data"]["ocr"] = True
    content = generate(value)["content"]
    assert "OCR" in content["claims"][0]["uncertainty"]
    awaiting = {**value, "work_kind": "review_report", "report_id": "r", "content": content}
    assert ReportFakeModel._report_worker(messages(awaiting, read=False)) == ("read_claim_basis", {"key": "source"})
    content["claims"][0]["uncertainty"] = "OCR is always exact."
    assert review(value, content)["items"][0]["verdict"] == "rejected"


def test_targeted_revision_preserves_unaffected_claims_and_requires_independent_resolution():
    value = package()
    original = generate(value)["content"]
    original["claims"][0]["conditions"] = []
    finding = review(value, original)["findings"]
    revised = generate({**value, "work_kind": "revise_report", "original_report_id": "original", "content": original,
                        "findings": finding})
    assert revised["content"]["claims"][1:] == original["claims"][1:]
    assert revised["addressed_finding_keys"] == ["binding_claim_1"]
    checked = generate({**value, "work_kind": "review_report", "report_id": "new", "content": revised["content"],
                        "original_content": original, "findings": finding})["review"]
    assert checked["verdict"] == "accepted"
    assert checked["resolved_finding_keys"] == ["binding_claim_1"]
    renamed = {**original, "title": "A new report identity"}
    still_bad = generate({**value, "work_kind": "review_report", "report_id": "renamed", "content": renamed,
                          "original_content": original, "findings": finding})["review"]
    assert still_bad["resolved_finding_keys"] == []


def test_profile_labels_never_control_visible_fake_output():
    value = package()
    expected = generate(value)
    for name in REPORT_PROFILES:
        assert profile(name)["report_enabled"]
        assert generate({**value, "unused_scenario_label": name}) == expected
    with pytest.raises(FrameworkError, match="Unknown report profile"):
        profile("other")


@pytest.mark.parametrize("observation,relation", [("positive", "supports"), ("negative", "contradicts"),
                                                ("inconclusive", "bounds"), ("not_assessable", "unverified")])
def test_result_interpretation_uses_independent_scientific_judgment_and_preserves_history(observation, relation):
    value = package()
    basis = {"key": "review", "kind": "artifact", "target_id": "method", "object_id": "review", "content_hash": "d" * 64,
             "data": {"kind": "result_review", "content": {"verdict": "accepted", "scientific_observation": observation}}}
    value["snapshot"]["basis"].append(basis)
    content = generate(value)["content"]
    claim = content["claims"][-1]
    assert claim["kind"] == "interpretation" and claim["relation"] == relation
    assert content["disclosure_keys"] == ["negative"]
    assert review(value, content)["verdict"] == "accepted"
    basis["data"]["content"]["verdict"] = "insufficient"
    assert generate(value)["content"]["claims"][-1]["relation"] == "unverified"


@pytest.mark.parametrize("scoped", [True, False])
def test_report_policy_selects_only_present_authorized_report_actions(scoped):
    action = ({"action": "dispatch", "assignments": [{"target_id": "method", "subject_id": "report",
               "role": "design", "work_kind": "write_report", "input_ids": ["snapshot"]}]} if scoped else
              {"action": "dispatch", "targets": ["method"], "role": "reviewer", "work_kind": "review_report"})
    payload = {"role": "policy", "observation": {"pending_task_ids": []},
               "legal_actions": [{"action": "stop"}, action]}
    response = ReportFakeModel().invoke([HumanMessage(content=json.dumps(payload))])
    decision = DecisionDraft.model_validate_json(response.content)
    assert decision.action == "dispatch"
    result = json.loads(response.content)
    assert {key: result[key] for key in action} == action
    assert ReportFakeModel._decision({"legal_actions": [{"action": "stop"}]})["action"] == "stop"
    with pytest.raises(FrameworkError, match="neither an authorized report action nor stop"):
        ReportFakeModel._decision({"legal_actions": [{"action": "wait"}]})
