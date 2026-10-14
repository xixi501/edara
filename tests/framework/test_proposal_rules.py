"""Scientific boundary checks use records, not provider scenarios or answer keys."""
from copy import deepcopy

import pytest

from edara.framework.design.rules import (
    CRITERION_IDS, assessment_selectable, bind_materials, stage_obligations,
    validate_assessment, validate_comparison, validate_method, validate_plan,
    validate_review, validate_revision,
)
from edara.framework.design.rubrics_data import SPEC
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import (
    CandidateAssessment, CandidateComparison, HypothesisCandidate, MethodDesign,
    ProposalReview, RevisionRecord, ValidationPlan,
)


def scientific_record(identity, kind, data):
    return {"artifact_id": identity, "kind": kind, "data": data,
            "review_status": "accepted", "current": True}


def materials():
    return [
        scientific_record("atom-shared", "atom", {
            "mechanism": "Share cross-sample statistics", "conditions": ["Exchangeable samples"],
            "limitations": ["Sharing may induce dependence"]}),
        scientific_record("atom-independent", "atom", {
            "mechanism": "Estimate independent sampling variance", "conditions": ["Independent samples", "Finite variance"],
            "limitations": ["No dependent-sample guarantee"]}),
        scientific_record("evidence-shared", "statement", {"statement": "Variance fell under exchangeability"}),
        scientific_record("evidence-independent", "statement", {"statement": "Coverage holds for independent samples"}),
    ]


def candidate(identity="candidate-v1", *, third=False):
    uses = [{"key": "share", "atom_id": "atom-shared", "evidence_ids": ["evidence-shared"],
             "target_context": ["Exchangeable samples"], "adaptation": "Pool cross-sample statistics",
             "claim": "Sharing can reduce variance"},
            {"key": "infer", "atom_id": "atom-independent", "evidence_ids": ["evidence-independent"],
             "target_context": ["Independent samples", "Finite variance"], "adaptation": "Use the source variance estimator",
             "claim": "Intervals have nominal coverage under independence"}]
    if third:
        uses.append(uses[0] | {"key": "replicate", "adaptation": "Share only within separate replication blocks"})
    payload = HypothesisCandidate(title="Conditional variance proposal", mechanism="Pool then estimate intervals",
        target_context=("Independent finite-variance samples",), predictions=("Pooling reduces variance",),
        falsifiers=("Coverage below the declared bound",), alternative_explanations=("Dependence creates artificial precision",),
        scope=("Finite-variance synthetic task",), material_uses=uses)
    result = scientific_record(identity, "candidate", payload.model_dump(mode="json"))
    result["bound_materials"] = [item.model_dump(mode="json") for item in bind_materials(payload, materials())]
    return result


def obligation(key="coverage", affected=("share", "infer")):
    return {"key": key, "affected_ids": list(affected), "condition": "Pooling preserves usable coverage",
            "observation": "Empirical interval coverage on independent held-out repetitions",
            "support_rule": "Coverage within the prespecified tolerance", "refutation_rule": "Coverage below tolerance",
            "uncertainty_rule": "Uncertainty interval crosses the tolerance", "data_or_control": "Independent held-out simulation draws",
            "failure_impact": "Withdraw the nominal coverage claim", "stop_or_revise": "Stop pooling if coverage fails"}


def assessment(record, *, interaction="unknown"):
    uses = record["data"]["material_uses"]
    pairs = []
    for left in uses:
        for right in uses:
            if left["key"] == right["key"]:
                continue
            unknown = left["key"] == "share" and right["key"] == "infer"
            pairs.append({"from_key": left["key"], "to_key": right["key"],
                          "judgment": interaction if unknown else "no_interaction",
                          "affected_conditions": ["Independent samples"] if unknown else [],
                          "reason": "Shared information may violate the receiving independence assumption" if unknown else "This later step does not change the earlier input generation",
                          "evidence_ids": ["evidence-independent"] if unknown else [],
                          "obligation_keys": ["coverage"] if unknown and interaction == "unknown" else []})
    return CandidateAssessment(candidate_id=record["artifact_id"],
        conditions=[{"material_key": use["key"], "judgment": "supported", "reason": "The declared individual use retains its source assumptions",
                     "evidence_ids": use["evidence_ids"]} for use in uses],
        interactions=pairs, obligations=[obligation()] if interaction == "unknown" else [],
        reason="Separate component support does not establish the combined guarantee")


def method(record):
    return MethodDesign(candidate_id=record["artifact_id"], inputs=("Independent draws",), outputs=("Intervals",),
        definition="Compute shared statistics then report conditional intervals", intervention="Sharing of statistics",
        control_difference="The control uses the same draws without sharing", information_boundary="No held-out labels are visible",
        conditions=tuple(dict.fromkeys(condition for use in record["bound_materials"] for condition in use["original_conditions"])),
        preparation=("Implement independent held-out simulations",))


def plan(method_record, obligations):
    return ValidationPlan(candidate_id=method_record["data"]["candidate_id"], method_id=method_record["artifact_id"],
        groups=("Sharing", "Independent baseline"), data_uses=("Training and held-out simulation are separate",),
        analysis_unit="Independent simulation replication", metrics=("Interval coverage", "Interval width"),
        repetitions="100 independent replications", aggregation="Mean coverage over replications",
        parameters=("Nominal coverage 0.95",), budget="At most 1000 synthetic draws per group",
        stopping_rules=("Stop on reproducible coverage failure",),
        interpretation_rules=("Treat a wide uncertainty interval as inconclusive",), obligations=obligations)


def review():
    return ProposalReview(candidate_id="candidate-v1", method_id="method-v1", plan_id="plan-v1",
        rubrics=[{"criterion_id": identity, "applicability": "applicable", "rating": "stage_adequate",
                  "reason": "The recorded proposal defines a checkable requirement for this stage",
                  "artifact_ids": ["candidate-v1", "method-v1", "plan-v1"]} for identity in CRITERION_IDS])


def finding(identity="candidate-v1", location="material_uses.0.adaptation"):
    return {"key": "dependent-pooling", "artifact_id": identity, "locations": [location],
            "reason": "Pooling changes the input independence used by the interval guarantee",
            "required_change": "Remove cross-sample information sharing or constrain the claim", "criterion_id": "att-01"}


def revision(location="material_uses.0.adaptation"):
    return RevisionRecord(original_ids=("candidate-v1",), finding_keys=("dependent-pooling",),
        changed_locations=(location,), expected_resolution="Disable cross-sample information exchange")


def assert_failure(code, call):
    with pytest.raises(FrameworkError) as error:
        call()
    assert error.value.code == code


def test_material_binding_copies_complete_source_conditions_and_limitations():
    record = candidate()
    use = record["bound_materials"][1]
    assert use["original_conditions"] == ["Independent samples", "Finite variance"]
    assert use["original_limitations"] == ["No dependent-sample guarantee"]
    assert "original_conditions" not in record["data"]["material_uses"][1]
    sources = materials()
    sources[1]["data"]["conditions"].append("A separately supplied source condition")
    rebound = bind_materials(record["data"], sources)
    assert rebound[1].original_conditions[-1] == "A separately supplied source condition"


@pytest.mark.parametrize("mutation,code", [
    (lambda records: records[0].update(review_status="not_reviewed"), "unreviewed_evidence"),
    (lambda records: records[2].update(review_status="not_reviewed"), "unreviewed_evidence"),
    (lambda records: records[2].update(current=False), "stale"),
    (lambda records: records.pop(2), "unbound_source"),
    (lambda records: records[2].update(kind="candidate"), "artifact_kind"),
])
def test_material_binding_rejects_unavailable_or_unreviewed_evidence(mutation, code):
    payload, records = candidate()["data"], materials()
    mutation(records)
    assert_failure(code, lambda: bind_materials(payload, records))


@pytest.mark.parametrize("references,code", [
    (("atom-shared",), "artifact_kind"),
    (("evidence-shared", "atom-shared"), "artifact_kind"),
    (("atom-independent",), "artifact_kind"),
    (("span-from-document",), "unbound_source"),
    (("source-paper",), "unbound_source"),
    (("share",), "unbound_source"),
])
def test_material_evidence_rejects_atoms_spans_sources_and_local_keys(references, code):
    payload = candidate()["data"]
    payload["material_uses"][0]["evidence_ids"] = list(references)
    original = deepcopy(payload)
    assert_failure(code, lambda: bind_materials(payload, materials()))
    assert payload == original  # Rejection never remaps a reference or repairs the draft.


@pytest.mark.parametrize("references", [
    ("evidence-shared",), ("relation-shared",), ("evidence-shared", "relation-shared"),
])
def test_material_statements_and_relations_keep_exact_scientific_content(references):
    payload, records = candidate()["data"], materials()
    records.append(scientific_record("relation-shared", "relation", {"relation": "supports"}))
    payload["material_uses"][0]["evidence_ids"] = list(references)
    original = deepcopy(payload)
    bound = bind_materials(payload, records)
    assert payload == original and bound[0].evidence_ids == references
    assert bound[0].model_dump(mode="json", exclude={"original_conditions", "original_limitations"}) == original["material_uses"][0]
    assert bound[0].original_conditions == tuple(records[0]["data"]["conditions"])
    assert bound[0].original_limitations == tuple(records[0]["data"]["limitations"])


def test_same_atom_has_independent_uses_and_all_six_directional_checks():
    record = candidate(third=True)
    result = assessment(record)
    assert len(record["bound_materials"]) == 3
    assert len(result.interactions) == 6
    validate_assessment(record, result)
    assert assessment_selectable(result)
    assert_failure("interaction_coverage", lambda: validate_assessment(record, result.model_copy(update={"interactions": result.interactions[:-1]})))
    duplicate = result.interactions[:-1] + (result.interactions[0],)
    assert_failure("interaction_coverage", lambda: validate_assessment(record, result.model_copy(update={"interactions": duplicate})))


def test_supported_components_do_not_approve_a_contradicted_combination():
    record = candidate()
    result = assessment(record, interaction="contradicted")
    validate_assessment(record, result)
    assert all(item.judgment == "supported" for item in result.conditions)
    assert not assessment_selectable(result)


def test_assessment_preserves_version_and_complete_source_binding():
    record = candidate()
    result = assessment(record)
    assert_failure("version_mismatch", lambda: validate_assessment(record, result.model_copy(update={"candidate_id": "candidate-v2"})))
    record["bound_materials"][0]["adaptation"] = "Unrecorded replacement"
    assert_failure("unbound_condition", lambda: validate_assessment(record, result))


def test_assessment_requires_each_condition_once_and_correct_direction():
    record = candidate()
    result = assessment(record)
    assert_failure("condition_coverage", lambda: validate_assessment(record, result.model_copy(update={"conditions": result.conditions[:1]})))
    interactions = (result.interactions[0].model_copy(update={"affected_conditions": ("Exchangeable samples",)}), result.interactions[1])
    assert_failure("unbound_condition", lambda: validate_assessment(record, result.model_copy(update={"interactions": interactions})))


def test_no_interaction_cannot_hide_a_declared_condition_effect():
    record = candidate()
    result = assessment(record)
    changed = result.interactions[0].model_copy(update={"judgment": "no_interaction"})
    assert_failure("interaction_conflict", lambda: validate_assessment(record, result.model_copy(update={"interactions": (changed, result.interactions[1])})))


@pytest.mark.parametrize("change", [
    {"obligations": ()},
    {"obligations": [obligation(affected=("share",))]},
    {"obligations": [obligation() | {"data_or_control": "  "}]},
    {"obligations": [obligation() | {"refutation_rule": obligation()["support_rule"]}]},
])
def test_unknown_requires_concrete_distinguishable_validation(change):
    record = candidate()
    payload = assessment(record).model_dump() | change
    assert_failure("validation_obligation", lambda: validate_assessment(record, payload))


def test_comparison_binds_each_exact_assessment_and_can_prefer_second_candidate():
    first, second = candidate(), candidate("candidate-b-v1")
    blocked = scientific_record("assessment-a", "assessment", assessment(first, interaction="contradicted").model_dump())
    viable = scientific_record("assessment-b", "assessment", assessment(second).model_dump())
    comparison = CandidateComparison(candidate_ids=(first["artifact_id"], second["artifact_id"]),
        assessment_ids=(blocked["artifact_id"], viable["artifact_id"]), recommendation="select",
        preferred_candidate_id=second["artifact_id"], reasons=("Only the second assessment retains a checkable unknown without contradiction",))
    validate_comparison(comparison, [first, second], [blocked, viable])
    comparison_finding = finding(identity=second["artifact_id"])
    assert_failure("candidate_blocked", lambda: validate_comparison(
        comparison.model_dump() | {"findings": [comparison_finding]},
        [first, second], [blocked, viable]))
    assert_failure("candidate_blocked", lambda: validate_comparison(comparison.model_copy(update={"preferred_candidate_id": first["artifact_id"]}), [first, second], [blocked, viable]))
    assert_failure("version_mismatch", lambda: validate_comparison(comparison.model_copy(update={"assessment_ids": ("assessment-b", "assessment-a")}), [first, second], [blocked, viable]))
    blocked["current"] = False
    assert_failure("stale", lambda: validate_comparison(comparison, [first, second], [blocked, viable]))


def test_method_and_plan_carry_unknowns_without_claiming_experiment_completion():
    record = candidate()
    checked, design = assessment(record), method(record)
    validate_method(record, design)
    method_record = scientific_record("method-v1", "method", design.model_dump())
    protocol = plan(method_record, checked.obligations)
    validate_plan(method_record, protocol, checked.obligations)
    assert protocol.experiment_status == "not_run"
    assert checked.interactions[0].judgment == "unknown"
    assert protocol.obligations == checked.obligations
    assert_failure("condition_transfer", lambda: validate_method(record, design.model_copy(update={"conditions": ("Finite variance",)})))
    assert_failure("version_mismatch", lambda: validate_plan(method_record, protocol.model_copy(update={"method_id": "method-v2"}), checked.obligations))
    assert_failure("obligation_transfer", lambda: validate_plan(method_record, protocol.model_copy(update={"obligations": ()}), checked.obligations))
    changed = protocol.obligations[0].model_copy(update={"condition": "This unknown has been proved"})
    assert_failure("obligation_transfer", lambda: validate_plan(method_record, protocol.model_copy(update={"obligations": (changed,)}), checked.obligations))


def test_final_review_checks_coverage_not_a_total_score_or_execution_results():
    result = review()
    allowed = ("candidate-v1", "method-v1", "plan-v1")
    validate_review(result, allowed)
    assert SPEC["rating_policy"]["no_total_score"] is True
    assert SPEC["rating_policy"]["no_automatic_approval"] is True
    assert len(stage_obligations("candidate")) == 6 < len(stage_obligations("review_proposal")) == 14
    # A completed negative judgment is a valid review; the repository preserves
    # findings and determines open_issues rather than pretending parsing failed.
    failed = result.rubrics[0].model_copy(update={"rating": "not_met"})
    negative = result.model_dump() | {"rubrics": [failed.model_dump(), *[item.model_dump() for item in result.rubrics[1:]]],
                                    "findings": [finding() | {"criterion_id": CRITERION_IDS[0]}]}
    validate_review(negative, allowed)
    assert_failure("finding_binding", lambda: validate_review(result.model_copy(update={"rubrics": (failed, *result.rubrics[1:])}), allowed))
    assert_failure("rubric_coverage", lambda: validate_review(result.model_copy(update={"rubrics": result.rubrics[:-1]}), allowed))
    assert_failure("rubric_coverage", lambda: validate_review(result.model_copy(update={"rubrics": (*result.rubrics[:-1], result.rubrics[0])}), allowed))


def test_deferred_or_inapplicable_criteria_still_need_reasons():
    result, allowed = review(), ("candidate-v1", "method-v1", "plan-v1")
    pending = result.rubrics[0].model_copy(update={"applicability": "deferred", "reason": "Actual observations belong to the subsequent experiment stage"})
    validate_review(result.model_copy(update={"rubrics": (pending, *result.rubrics[1:])}), allowed)
    empty = pending.model_copy(update={"reason": " "})
    assert_failure("rubric_coverage", lambda: validate_review(result.model_copy(update={"rubrics": (empty, *result.rubrics[1:])}), allowed))
    hidden = result.rubrics[0].model_copy(update={"artifact_ids": ("other-run-method",)})
    assert_failure("unread_artifact", lambda: validate_review(result.model_copy(update={"rubrics": (hidden, *result.rubrics[1:])}), allowed))


@pytest.mark.parametrize("mutation,location", [
    (lambda data: data.update(title="A renamed successful proposal"), "title"),
    (lambda data: data["material_uses"][0].update(key="new-short-id"), "material_uses.0.key"),
    (lambda data: data.update(judgment="supported"), "judgment"),
    (lambda data: data["material_uses"][0].update(adaptation=" Pool   cross-sample statistics "), "material_uses.0.adaptation"),
])
def test_label_identity_and_formatting_cannot_clear_conflicts(mutation, location):
    old, new = candidate()["data"], deepcopy(candidate()["data"])
    mutation(new)
    assert_failure("ineffective_revision", lambda: validate_revision(old, new, revision(location), [finding()]))


def test_unrelated_real_edit_cannot_resolve_the_original_location():
    old, new = candidate()["data"], deepcopy(candidate()["data"])
    new["predictions"].append("An unrelated additional prediction")
    assert_failure("ineffective_revision", lambda: validate_revision(old, new, revision("predictions"), [finding()]))


@pytest.mark.parametrize("location", ["material_uses.0.adaptation", "material_uses[0].adaptation", "/material_uses/0/adaptation"])
def test_targeted_mechanism_change_is_reviewable_but_not_automatically_resolved(location):
    old, new = candidate()["data"], deepcopy(candidate()["data"])
    new["material_uses"][0]["adaptation"] = "Compute statistics independently for each held-out replication"
    validate_revision(old, new, revision(location), [finding(location=location)])
    assert "review_status" not in new
    assert old["material_uses"][0]["adaptation"] == "Pool cross-sample statistics"


def test_revision_requires_original_findings_and_declares_every_actual_change():
    old, new = candidate()["data"], deepcopy(candidate()["data"])
    new["material_uses"][0]["adaptation"] = "Compute each sample independently"
    assert_failure("finding_binding", lambda: validate_revision(old, new, revision(), [finding(identity="candidate-b-v1")]))
    assert_failure("revision_binding", lambda: validate_revision(old, new, revision().model_copy(update={"finding_keys": ("invented-finding",)}), [finding()]))
    new["scope"].append("An extra condition not recorded in the revision")
    assert_failure("revision_binding", lambda: validate_revision(old, new, revision(), [finding()]))


def test_linked_method_plan_revision_keeps_artifact_locations_separate():
    old = {"method": {"definition": "Share all samples", "conditions": ["Independent samples"]},
           "plan": {"analysis_unit": "Sample", "method_id": "method-v1"}}
    new = deepcopy(old)
    new["method"]["definition"] = "Process independent replication blocks"
    new["plan"].update(analysis_unit="Independent replication block", method_id="method-v2")
    edit = RevisionRecord(original_ids=("method-v1", "plan-v1"), finding_keys=("dependent-pooling",),
        changed_locations=("method.definition", "plan.analysis_unit"), expected_resolution="Match the analysis unit to independent blocks")
    validate_revision(old, new, edit, [finding(identity="method-v1", location="method.definition")])


def test_review_resolution_is_a_separate_independent_claim_with_evidence():
    result = review().model_copy(update={"resolved_finding_keys": ("dependent-pooling",)})
    allowed = ("candidate-v1", "method-v1", "plan-v1")
    assert_failure("finding_binding", lambda: validate_review(result, allowed))
    validate_review(result.model_copy(update={"resolution_evidence": ("The revised Method removes cross-sample exchange at the original affected operation",)}), allowed)
