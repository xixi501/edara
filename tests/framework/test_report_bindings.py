"""Mechanical provenance cannot be replaced by an asserted review verdict."""
from copy import deepcopy
import hashlib
import json

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.reporting import ReportContent, ReportDraft, ReportFinding, ReportReview, ReportSnapshot
from edara.framework.providers.reporting_fake import ReportFakeModel
from edara.framework.reporting.bindings import validate_content, validate_review


def fixture():
    text = "The reported gain was 0.5 under sample_size >= 4."
    text_hash = hashlib.sha256(text.encode()).hexdigest()
    bases = [
        {"key": "source", "kind": "span", "target_id": "q", "object_id": "span", "content_hash": text_hash,
         "data": {"text": text, "source": {"source_id": "source", "title": "Source paper"}, "document_id": "doc", "span_id": "span", "page": 1,
                  "ref": {"run_id": "run", "document_id": "doc", "span_id": "span", "page": 1, "start": 0, "end": len(text), "text_sha256": text_hash},
                  "conditions": ["sample_size >= 4"], "review": {"verdict": "accepted"}}},
        {"key": "method", "kind": "artifact", "target_id": "q", "object_id": "method", "content_hash": "b" * 64,
         "data": {"kind": "method", "content": {"definition": "Use coefficient=0.5.", "conditions": ["sample_size >= 4"]}}},
        {"key": "q3", "kind": "quantity", "target_id": "q", "object_id": "analysis", "content_hash": "c" * 64,
         "data": {"value": -0.75, "unit": "squared_error", "verification_status": "verified", "scientific_observation": "negative"}},
        {"key": "stop", "kind": "fact", "target_id": "q", "object_id": "stop", "content_hash": "d" * 64,
         "data": {"text": "Stopped after 2 technical repairs."}}]
    snapshot = ReportSnapshot(run_id="run", snapshot_id="snapshot", target_ids=("q",), manifest_ids=(), source_version="frozen",
        basis=tuple(bases), disclosures=({"key": "negative", "target_id": "q", "kind": "negative", "object_ids": ["result"],
                                        "text": "Original negative result retained."},), scientific_states={"q": {"status": "open_issues"}},
        dependencies=(), view_fingerprints={"q": "version"}, as_of="now")
    package = {"kind": "report_package", "work_kind": "write_report", "snapshot": snapshot.model_dump(mode="json")}
    messages = [HumanMessage(content=json.dumps(package))]
    messages.extend(ToolMessage(name="read_quantity" if b["kind"] == "quantity" else "read_claim_basis",
                                tool_call_id=b["key"], content=json.dumps(b)) for b in bases)
    draft = ReportDraft.model_validate(ReportFakeModel._report_worker(messages)[1])
    content = draft.content
    package.update(work_kind="review_report", report_id="report", content=content.model_dump(mode="json"))
    messages[0].content = json.dumps(package)
    review = ReportDraft.model_validate(ReportFakeModel._report_worker(messages)[1]).review
    reads = tuple(b.key for b in snapshot.basis)
    return snapshot, content, review, reads


def replace_claim(content, index, **changes):
    claims = list(content.claims)
    claims[index] = claims[index].model_copy(update=changes)
    return content.model_copy(update={"claims": tuple(claims)})


def test_generated_numeric_sources_and_plan_parameters_stay_in_bound_attachments():
    snapshot, content, review, reads = fixture()
    validate_content(snapshot, content, reads)
    validate_review(snapshot, content, "report", review, reads)
    assert "0.5" in content.claims[0].quote and "0.5" not in content.claims[0].text
    assert "0.5" not in content.claims[1].text
    assert content.claims[1].conditions == ("sample_size >= 4",)
    assert "{{quantity:q3}}" in content.claims[2].text
    assert content.claims[3].kind == "limitation"


@pytest.mark.parametrize("mutation", ["foreign_basis", "unread_basis", "foreign_read", "foreign_target", "duplicate_basis", "foreign_source_run"])
def test_cross_snapshot_and_actual_read_boundaries(mutation):
    snapshot, content, _, reads = fixture()
    if mutation == "foreign_basis":
        content = replace_claim(content, 0, basis_keys=("another-snapshot",))
    elif mutation == "unread_basis":
        reads = reads[1:]
    elif mutation == "foreign_read":
        reads = (*reads, "another-snapshot")
    elif mutation == "foreign_target":
        snapshot = snapshot.model_copy(update={"basis": (snapshot.basis[0].model_copy(update={"target_id": "foreign"}), *snapshot.basis[1:])})
    elif mutation == "duplicate_basis":
        snapshot = snapshot.model_copy(update={"basis": (*snapshot.basis, snapshot.basis[0])})
    else:
        data = deepcopy(snapshot.basis[0].data)
        data["ref"]["run_id"] = "other-run"
        snapshot = snapshot.model_copy(update={"basis": (snapshot.basis[0].model_copy(update={"data": data}), *snapshot.basis[1:])})
    with pytest.raises(FrameworkError):
        validate_content(snapshot, content, reads)


@pytest.mark.parametrize("text", ["The effect is 0.8.", "The effect is −１.", "The effect is 1e-5.",
                                "The effect is ∞.", "{{quantity:other}}", "{{quantity:source}}", "{{quantity:q3}"])
def test_numeric_values_and_tokens_cannot_be_forged(text):
    snapshot, content, _, reads = fixture()
    content = replace_claim(content, 2, text=text)
    with pytest.raises(FrameworkError):
        validate_content(snapshot, content, reads)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), "0.75", True, None])
def test_nonfinite_or_non_numeric_bound_values_cannot_enter_report(value):
    snapshot, content, _, reads = fixture()
    quantity = snapshot.basis[2].model_copy(update={"data": {**snapshot.basis[2].data, "value": value}})
    snapshot = snapshot.model_copy(update={"basis": (*snapshot.basis[:2], quantity, *snapshot.basis[3:])})
    with pytest.raises(FrameworkError):
        validate_content(snapshot, content, reads)


def test_numeric_conditions_are_exact_source_data_and_uncertainty_cannot_hide_numbers():
    snapshot, content, _, reads = fixture()
    with pytest.raises(FrameworkError, match="numeric condition"):
        validate_content(snapshot, replace_claim(content, 0, conditions=("sample_size >= 2",)), reads)
    with pytest.raises(FrameworkError, match="Scientific numbers"):
        validate_content(snapshot, replace_claim(content, 2, uncertainty="The confidence is 0.99."), reads)


@pytest.mark.parametrize("mutation", ["text", "missing_location", "repeated_phrase", "ambiguous_spans", "artifact_only"])
def test_quote_requires_an_exact_unambiguous_source_location(mutation):
    snapshot, content, _, reads = fixture()
    if mutation == "text":
        content = replace_claim(content, 0, quote="A better result than the source reported.")
    elif mutation == "missing_location":
        data = {**snapshot.basis[0].data, "ref": {}}
        snapshot = snapshot.model_copy(update={"basis": (snapshot.basis[0].model_copy(update={"data": data}), *snapshot.basis[1:])})
    elif mutation == "repeated_phrase":
        data = {**snapshot.basis[0].data, "text": "Same phrase. Same phrase."}
        snapshot = snapshot.model_copy(update={"basis": (snapshot.basis[0].model_copy(update={"data": data}), *snapshot.basis[1:])})
        content = replace_claim(content, 0, quote="Same phrase.")
    elif mutation == "ambiguous_spans":
        other = snapshot.basis[0].model_copy(update={"key": "other-span"})
        snapshot = snapshot.model_copy(update={"basis": (*snapshot.basis, other)})
        reads = (*reads, "other-span")
        content = replace_claim(content, 0, basis_keys=("source", "other-span"))
    else:
        content = replace_claim(content, 0, basis_keys=("method",), conditions=())
    with pytest.raises(FrameworkError):
        validate_content(snapshot, content, reads)


def test_plan_is_not_an_observation_and_result_is_not_a_hypothesis_artifact():
    snapshot, content, _, reads = fixture()
    with pytest.raises(FrameworkError, match="plans are not results"):
        validate_content(snapshot, replace_claim(content, 1, kind="observation"), reads)
    with pytest.raises(FrameworkError, match="design artifact"):
        validate_content(snapshot, replace_claim(content, 2, kind="hypothesis"), reads)


def test_tables_disclosures_and_reserved_blocks_cannot_evade_coverage():
    snapshot, content, _, reads = fixture()
    bad_table = content.tables[0].model_copy(update={"quantity_keys": ("source",)})
    with pytest.raises(FrameworkError, match="quantity basis"):
        validate_content(snapshot, content.model_copy(update={"tables": (bad_table,)}), reads)
    with pytest.raises(FrameworkError, match="complete snapshot disclosure"):
        validate_content(snapshot, content.model_copy(update={"disclosure_keys": ()}), reads)
    with pytest.raises(FrameworkError, match="collides"):
        validate_content(snapshot, content.model_copy(update={"sections": (content.sections[0].model_copy(update={"key": "abstract"}),)}), reads)


@pytest.mark.parametrize("mutation", ["report_id", "claim", "blocks", "disclosures", "unread", "negative_item", "open_finding", "foreign_basis"])
def test_asserted_acceptance_cannot_forge_complete_independent_review(mutation):
    snapshot, content, review, reads = fixture()
    if mutation == "report_id":
        review = review.model_copy(update={"report_id": "foreign"})
    elif mutation == "claim":
        review = review.model_copy(update={"items": review.items[1:]})
    elif mutation == "blocks":
        review = review.model_copy(update={"covered_blocks": review.covered_blocks[1:]})
    elif mutation == "disclosures":
        review = review.model_copy(update={"disclosure_keys": ()})
    elif mutation == "unread":
        reads = reads[1:]
    elif mutation == "negative_item":
        review = review.model_copy(update={"items": (review.items[0].model_copy(update={"verdict": "rejected"}), *review.items[1:])})
    elif mutation == "open_finding":
        review = review.model_copy(update={"findings": (ReportFinding(key="gap", location="claim:claim_1", reason="Still unsupported", required_change="Read evidence"),)})
    else:
        review = review.model_copy(update={"items": (review.items[0].model_copy(update={"basis_keys": ("other-run",)}), *review.items[1:])})
    with pytest.raises(FrameworkError):
        validate_review(snapshot, content, "report", review, reads)


def test_resolution_requires_original_problem_changed_location_and_new_passing_review():
    snapshot, content, review, reads = fixture()
    old = replace_claim(content, 0, uncertainty="")
    finding = ReportFinding(key="original-gap", location="claim:claim_1", reason="Condition boundary missing", required_change="Preserve the source limitation")
    solved = review.model_copy(update={"resolved_finding_keys": (finding.key,)})
    validate_review(snapshot, content, "report", solved, reads, original_content=old, original_findings=(finding,))
    with pytest.raises(FrameworkError, match="explicitly resolve"):
        validate_review(snapshot, content, "report", review, reads, original_content=old, original_findings=(finding,))
    with pytest.raises(FrameworkError, match="actual change"):
        validate_review(snapshot, content, "report", solved, reads, original_content=content, original_findings=(finding,))
    with pytest.raises(FrameworkError, match="original issues"):
        validate_review(snapshot, content, "report", solved, reads, original_content=old, original_findings=())
    with pytest.raises(FrameworkError, match="passing new review"):
        validate_review(snapshot, content, "report", solved.model_copy(update={"verdict": "rejected"}), reads,
                        original_content=old, original_findings=(finding,))
    renamed = content.model_copy(update={"title": "A renamed report"})
    with pytest.raises(FrameworkError, match="actual change"):
        validate_review(snapshot, renamed, "report", solved, reads, original_content=content, original_findings=(finding,))


def test_mechanical_checks_do_not_pretend_to_understand_universal_paraphrases():
    snapshot, content, _, reads = fixture()
    rewritten = replace_claim(content, 0, text="This method succeeds in every population.")
    # Exact provenance is necessary, not semantic acceptance. The independent
    # fake Reviewer returns insufficient for this unknown broadened paraphrase.
    validate_content(snapshot, rewritten, reads)
    package = {"kind": "report_package", "work_kind": "review_report", "report_id": "report",
               "content": rewritten.model_dump(mode="json"), "snapshot": snapshot.model_dump(mode="json")}
    messages = [HumanMessage(content=json.dumps(package)), *[
        ToolMessage(content=basis.model_dump_json(), name="read_quantity" if basis.kind == "quantity" else "read_claim_basis",
                    tool_call_id=basis.key) for basis in snapshot.basis]]
    result = ReportDraft.model_validate(ReportFakeModel._report_worker(messages)[1])
    assert result.review.items[0].verdict == "insufficient"
