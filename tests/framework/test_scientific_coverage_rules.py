"""Opt-in scientific judgments bind claims and duties, without scoring research."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from edara.framework.design import rules
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import (
    ExtractionModuleCoverage, MaterialCoverageReview, SCIENTIFIC_COVERAGE_CONTRACT,
)
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.proposal import CandidateAssessment, RubricJudgment
from edara.framework.domain.science import ScienceDraft, TaskPackage
from test_live_provider import config
from test_proposal_rules import candidate, assessment, obligation, review


def scientific_assessment(record=None):
    record = record or candidate()
    value = assessment(record).model_dump(mode="json")
    keys = [use["key"] for use in record["data"]["material_uses"]]
    value["obligations"] = [obligation(affected=(record["artifact_id"], *keys))]
    value["rubrics"] = [{"criterion_id": key, "applicability": "applicable", "rating": "stage_adequate",
        "reason": "The candidate states a falsifiable conditional comparison; no experimental success is assumed.",
        "artifact_ids": [record["artifact_id"]]} for key in rules.CRITERION_IDS]
    value["claims"] = []
    for location in rules.required_claim_locations(record):
        empirical = location == "mechanism" or location.startswith("predictions.")
        value["claims"].append({"location": location, "kind": "hypothesis" if empirical else "fact",
            "reason": "The source reports component behavior; the proposed combined outcome remains untested.",
            "evidence_ids": ["evidence-shared", "evidence-independent"], "material_keys": keys,
            "obligation_keys": ["coverage"] if empirical else [],
            "conditions": ["Source assumptions must hold for the proposed comparison"],
            "experimental_basis": "Only original component experiments exist; the proposed combined experiment has not run.",
            "limitations": ["Source component effects do not prove the combination"],
            "source_independence": "Repeated references to one source are not independent replications."})
    value["contribution"] = {"nearest_work": [{"source_id": "source-shared", "evidence_ids": ["evidence-shared"],
        "candidate_locations": ["mechanism", "predictions.0"],
        "commonality": "Uses the published sharing mechanism under exchangeability.",
        "difference": "Tests whether its interaction with interval estimation changes coverage."}],
        "knowledge_gain": "Determine when pooling preserves coverage, including a negative or inconclusive outcome.",
        "reason": "Mechanism discrimination is useful even without claiming a novel component."}
    return record, value


def rejects(code, function):
    with pytest.raises(FrameworkError) as error:
        function()
    assert error.value.code == code


def test_scientific_coverage_opt_in_preserves_legacy_serialization_and_admission():
    legacy = config().model_dump(mode="json")
    assert "scientific_coverage_contract" not in legacy
    assert LiveRunConfig.model_validate(legacy).model_dump(mode="json") == legacy
    opted = LiveRunConfig.model_validate({**legacy, "scientific_coverage_contract": SCIENTIFIC_COVERAGE_CONTRACT})
    assert opted.scientific_coverage_contract == SCIENTIFIC_COVERAGE_CONTRACT
    with pytest.raises(ValidationError):
        LiveRunConfig.model_validate({**legacy, "scientific_coverage_contract": "future-unapproved-contract"})
    coverage = MaterialCoverageReview(sources=(), dimensions=()).model_dump(mode="json")
    assert coverage == {"sources": [], "dimensions": []}
    draft = ScienceDraft(kind="extract", text="Original extraction").model_dump(mode="json")
    assert "extraction_coverage" not in draft
    record, old = candidate(), assessment(candidate())
    assert not {"rubrics", "claims", "contribution"}.intersection(old.model_dump(mode="json"))
    rules.validate_assessment(record, old)
    assert rules.assessment_selectable(old)
    assert not rules.assessment_selectable(old, strict=True)
    rubric = RubricJudgment.model_validate(review().model_dump(mode="json")["rubrics"][0])
    assert "obligation_keys" not in rubric.model_dump(mode="json")
    package = TaskPackage(package_id="package", run_id="run", task_id="task", target_id="method",
        question="Scientific topic", question_revision=1, evidence_revision=0, obligations=(),
        conditions=(), counterevidence=(), gaps=(), source_ids=(), document_ids=(),
        required_span_ids=(), artifact_ids=())
    assert not {"scientific_coverage_contract", "extraction_requirements"}.intersection(package.model_dump(mode="json"))


def test_mechanism_discrimination_and_new_hypothesis_can_pass_without_claiming_observed_success():
    record, value = scientific_assessment()
    original = deepcopy(value)
    rules.validate_assessment(record, value, strict=True)
    assert rules.assessment_selectable(value, strict=True)
    assert value == original
    assert "negative or inconclusive" in value["contribution"]["knowledge_gain"]
    assert all(c["obligation_keys"] for c in value["claims"] if c["kind"] == "hypothesis")


@pytest.mark.parametrize("field", ["rubrics", "claims", "contribution"])
def test_strict_assessment_cannot_omit_an_early_scientific_duty(field):
    record, value = scientific_assessment()
    value.pop(field)
    rejects("rubric_coverage" if field == "rubrics" else "incomplete_assessment",
            lambda: rules.validate_assessment(record, value, strict=True))


@pytest.mark.parametrize("criterion", rules.EARLY_CORE_CRITERIA)
def test_core_criterion_cannot_be_labeled_not_applicable(criterion):
    record, value = scientific_assessment()
    next(r for r in value["rubrics"] if r["criterion_id"] == criterion)["applicability"] = "not_applicable"
    rejects("rubric_coverage", lambda: rules.validate_assessment(record, value, strict=True))


def test_core_criterion_cannot_be_deferred_even_with_a_valid_obligation():
    record, value = scientific_assessment()
    item = next(r for r in value["rubrics"] if r["criterion_id"] == "bas-01")
    item.update(applicability="deferred", obligation_keys=["coverage"])
    rejects("rubric_coverage", lambda: rules.validate_assessment(record, value, strict=True))


def test_actual_multi_material_bridge_cannot_be_waived_by_a_replication_label():
    record, value = scientific_assessment()
    record["data"]["scope"] = ["This study is a descriptive replication, not a combination"]
    next(r for r in value["rubrics"] if r["criterion_id"] == "att-01").update(
        applicability="not_applicable", reason="The author calls the study a replication.")
    assert "att-01" in rules.early_required_criteria(record, value)
    rejects("rubric_coverage", lambda: rules.validate_assessment(record, value, strict=True))


def test_single_material_requires_bridge_review_without_inventing_self_interactions():
    record = candidate()
    record["data"]["material_uses"] = record["data"]["material_uses"][:1]
    record["bound_materials"] = record["bound_materials"][:1]
    record, value = scientific_assessment(record)
    item = next(r for r in value["rubrics"] if r["criterion_id"] == "att-01")
    item.update(applicability="applicable", reason="One unchanged source mechanism is tested under its original conditions; there is no combination or transfer.")
    rules.validate_assessment(record, value, strict=True)
    assert rules.assessment_selectable(value, strict=True)
    assert value["interactions"] == []
    assert "att-01" in rules.early_required_criteria(record, value)
    item["applicability"] = "not_applicable"
    rejects("rubric_coverage", lambda: rules.validate_assessment(record, value, strict=True))


@pytest.mark.parametrize("claim_kind", ["fact", "inference", "hypothesis"])
def test_relabeling_a_single_material_transfer_cannot_remove_bridge_review(claim_kind):
    record = candidate()
    record["data"]["material_uses"] = record["data"]["material_uses"][:1]
    record["bound_materials"] = record["bound_materials"][:1]
    transfer = "Transfer pooling to nonexchangeable deployment groups."
    record["data"]["material_uses"][0]["adaptation"] = transfer
    record["bound_materials"][0]["adaptation"] = transfer
    record, value = scientific_assessment(record)
    next(c for c in value["claims"] if c["location"].endswith(".adaptation")).update(
        kind=claim_kind, obligation_keys=["coverage"] if claim_kind == "hypothesis" else [])
    next(r for r in value["rubrics"] if r["criterion_id"] == "att-01").update(
        applicability="not_applicable", reason="The author calls this descriptive replication.")
    rejects("rubric_coverage", lambda: rules.validate_assessment(record, value, strict=True))


@pytest.mark.parametrize("change,code", [
    (lambda value: value["claims"].pop(), "incomplete_assessment"),
    (lambda value: value["claims"][0].update(location="title"), "finding_binding"),
    (lambda value: value["claims"][0].update(location="bound_materials.0.adaptation"), "finding_binding"),
    (lambda value: value["claims"][0].update(location="predictions.90"), "finding_binding"),
    (lambda value: value["claims"][0].update(location="material_uses.0"), "finding_binding"),
    (lambda value: value["claims"].append(deepcopy(value["claims"][0]) | {"location": "candidate.mechanism"}), "incomplete_assessment"),
    (lambda value: value["claims"][0].update(evidence_ids=[]), "incomplete_assessment"),
    (lambda value: value["claims"][0].update(obligation_keys=[]), "validation_obligation"),
    (lambda value: value["claims"][0].update(obligation_keys=["invented-obligation"]), "validation_obligation"),
])
def test_claim_classification_requires_actual_fields_and_complete_scientific_binding(change, code):
    record, value = scientific_assessment()
    change(value)
    rejects(code, lambda: rules.validate_assessment(record, value, strict=True))


@pytest.mark.parametrize("field", ["conditions", "experimental_basis", "limitations", "source_independence"])
def test_located_claim_cannot_drop_conditions_experimental_context_or_source_dependence(field):
    record, value = scientific_assessment()
    value["claims"][0].pop(field)
    rejects("incomplete_assessment", lambda: rules.validate_assessment(record, value, strict=True))


@pytest.mark.parametrize("defect", ["missing_claim_evidence", "duplicate_claim_evidence",
                                   "duplicate_nearest_source", "duplicate_nearest_evidence"])
def test_reviewer_reference_defects_stay_in_existing_correctable_feedback_inventory(defect):
    from edara.framework.domain.review_failures import CORRECTABLE, NON_CORRECTABLE

    record, original = scientific_assessment()
    value = deepcopy(original)
    if defect == "missing_claim_evidence":
        value["claims"][0]["evidence_ids"] = []
    elif defect == "duplicate_claim_evidence":
        value["claims"][0]["evidence_ids"] *= 2
    elif defect == "duplicate_nearest_source":
        value["contribution"]["nearest_work"] *= 2
    else:
        value["contribution"]["nearest_work"][0]["evidence_ids"] *= 2
    failed_draft = deepcopy(value)
    with pytest.raises(FrameworkError) as failure:
        rules.validate_assessment(record, value, strict=True)
    assert failure.value.code == "incomplete_assessment"
    assert failure.value.code in CORRECTABLE and failure.value.code not in NON_CORRECTABLE
    assert value == failed_draft
    rules.validate_assessment(record, original, strict=True)
    assert rules.assessment_selectable(original, strict=True)
    # Author authorization and actual input integrity retain their original
    # dispositions; this repair does not grant another draw for those failures.
    assert "unbound_source" in NON_CORRECTABLE and "unbound_source" not in CORRECTABLE


def test_later_analysis_duty_can_be_deferred_only_with_an_exact_bound_obligation():
    record, value = scientific_assessment()
    item = next(r for r in value["rubrics"] if r["criterion_id"] == "ana-01")
    item.update(applicability="deferred", reason="Numerical precision is finalized before experiments, with the observation and three interpretation rules already bound.", obligation_keys=["coverage"])
    rules.validate_assessment(record, value, strict=True)
    assert rules.assessment_selectable(value, strict=True)
    value["obligations"][0]["affected_ids"] = ["another-candidate"]
    rejects("validation_obligation", lambda: rules.validate_assessment(record, value, strict=True))


def test_missing_nearest_work_is_a_recordable_blocking_gap_not_an_accepted_contribution():
    record, value = scientific_assessment()
    value["contribution"]["nearest_work"] = []
    rejects("incomplete_assessment", lambda: rules.validate_assessment(record, value, strict=True))
    value["contribution"]["needed_fact"] = "Inspect the closest prior pooling-and-interval comparison."
    rejects("finding_binding", lambda: rules.validate_assessment(record, value, strict=True))
    value["findings"] = [{"key": "nearest-work", "artifact_id": record["artifact_id"], "locations": ["mechanism"],
        "reason": "Closest comparison evidence is not established.", "required_change": value["contribution"]["needed_fact"],
        "criterion_id": "prb-02", "blocking": True, "required_action": "supplement"}]
    next(r for r in value["rubrics"] if r["criterion_id"] == "prb-02")["rating"] = "major_gap"
    rules.validate_assessment(record, value, strict=True)
    assert not rules.assessment_selectable(value, strict=True)


def test_unmet_early_criterion_requires_located_blocking_finding_and_prevents_selection():
    record, value = scientific_assessment()
    next(r for r in value["rubrics"] if r["criterion_id"] == "att-02")["rating"] = "major_gap"
    rejects("finding_binding", lambda: rules.validate_assessment(record, value, strict=True))
    value["findings"] = [{"key": "confounding", "artifact_id": record["artifact_id"], "locations": ["mechanism"],
        "reason": "The comparison confounds sharing with sample count.", "required_change": "Match sample count.",
        "criterion_id": "att-02", "blocking": True}]
    rules.validate_assessment(record, value, strict=True)
    assert not rules.assessment_selectable(value, strict=True)


def test_comparison_and_final_review_cannot_bypass_new_early_requirements():
    first, a = scientific_assessment(candidate("candidate-v1"))
    second, b = scientific_assessment(candidate("candidate-v2"))
    comparison = {"candidate_ids": [first["artifact_id"], second["artifact_id"]],
        "assessment_ids": ["assessment-1", "assessment-2"], "recommendation": "select",
        "preferred_candidate_id": first["artifact_id"], "reasons": ["Prefer a conditional test with bounded assumptions."]}
    assessments = [{"artifact_id": "assessment-1", "kind": "assessment", "data": a},
                   {"artifact_id": "assessment-2", "kind": "assessment", "data": b}]
    rules.validate_comparison(comparison, [first, second], assessments, strict=True)
    assessments[0]["data"] = assessment(first).model_dump(mode="json")
    rejects("rubric_coverage", lambda: rules.validate_comparison(comparison, [first, second], assessments, strict=True))
    final = review().model_dump(mode="json")
    final["rubrics"][0]["applicability"] = "not_applicable"
    allowed = {"candidate-v1", "method-v1", "plan-v1"}
    rules.validate_review(final, allowed)  # Original frozen admission is unchanged.
    rejects("rubric_coverage", lambda: rules.validate_review(final, allowed, strict=True,
        obligations=a["obligations"], candidate=first))
    final["rubrics"][0]["applicability"] = "applicable"
    later = next(item for item in final["rubrics"] if item["criterion_id"] == "ana-01")
    later.update(applicability="deferred", obligation_keys=["coverage"])
    rules.validate_review(final, allowed, strict=True, obligations=a["obligations"], candidate=first)
    rejects("validation_obligation", lambda: rules.validate_review(final, allowed, strict=True,
        obligations=(), candidate=first))


@pytest.mark.parametrize("affected", ["candidate-v1", "method-v1", "plan-v1", "share"])
def test_final_deferred_duty_accepts_exact_inspected_scientific_versions(affected):
    record, value = scientific_assessment()
    final = review().model_dump(mode="json")
    later = next(item for item in final["rubrics"] if item["criterion_id"] == "res-02")
    later.update(applicability="deferred", obligation_keys=["specific-duty"],
        reason="The precise implementation budget will be fixed before execution under this existing obligation.")
    duties = [obligation("specific-duty", affected=(affected,))]
    allowed = {"candidate-v1", "method-v1", "plan-v1"}
    rules.validate_review(final, allowed, strict=True, obligations=duties, candidate=record)
    duties[0]["affected_ids"] = ["unrelated-plan"]
    rejects("validation_obligation", lambda: rules.validate_review(final, allowed,
        strict=True, obligations=duties, candidate=record))


def test_extraction_modules_are_concrete_modules_and_can_reuse_prior_read_science():
    entries = [ExtractionModuleCoverage(source_id="source", document_id="document", module_id=module,
        module_kind="method", status="extracted", reason="The specific source mechanism was read and mapped.",
        span_ids=(span,), artifact_ids=(artifact,)) for module, span, artifact in (
            ("scale-conditioned-embedding", "span-scale", "atom-scale"),
            ("cross-view-aggregation", "span-views", "atom-views"))]
    draft = ScienceDraft(kind="extract", text="Two separate mechanisms, not six compulsory sections.",
                         extraction_coverage=entries)
    assert len(draft.extraction_coverage) == 2
    assert len({item.module_kind for item in draft.extraction_coverage}) == 1
    with pytest.raises(ValidationError):
        ScienceDraft(kind="acquire", text="Wrong role", extraction_coverage=entries)
