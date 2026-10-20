"""Structural scientific contracts, not an automated scientific verdict.

Immutable records and authorized references come from the repository. These
checks ensure that a reviewer has covered the declared material and that later
artifacts retain it. They cannot establish whether a scientific reason is true.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import re

from ..domain.contracts import FrameworkError
from ..domain.proposal import (
    CandidateAssessment, CandidateComparison, HypothesisCandidate, MaterialUse,
    MethodDesign, ProposalReview, RevisionRecord, ReviewFinding,
    ValidationObligation, ValidationPlan,
)
from .rubrics_data import SPEC


RULES_VERSION = "proposal-rules/v1"
CRITERION_IDS = tuple(item["criterion_id"] for item in SPEC["criteria"])
EARLY_CORE_CRITERIA = ("prb-01", "prb-02", "bas-01", "bas-02", "dat-01", "dat-02", "att-02")
_STAGES = {
    "candidate": ("prb-01", "prb-02", "att-01", "att-02", "dat-01", "res-01"),
    "method": ("bas-01", "bas-02", "att-01", "att-02", "dat-01", "dat-02", "res-01", "res-02"),
    "plan": ("bas-02", "dat-02", "ana-01", "ana-02", "res-02", "val-01", "val-02"),
}


def rubric_context(work_kind):
    """Complete immutable standard, including anchors and stage responsibility."""
    obligations = stage_obligations(work_kind)
    encoded = json.dumps(SPEC, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return {"schema_version": "edara.framework-rubric-context/v1", "version": SPEC["version"],
            "content_sha256": hashlib.sha256(encoded).hexdigest(), "specification": deepcopy(SPEC),
            "work_kind": work_kind, "applicable_criterion_ids": [x.split(":", 1)[0] for x in obligations],
            "instruction": "Apply the complete stage-relative anchors. Ratings do not waive blockers. "
                "Identify inspected content, evidence, remaining duties and the minimum resolution of each objection. "
                "A planned experiment is not an observed result. A justified negative study is not a failed design."}


def _require(condition, code, message):
    if not condition:
        raise FrameworkError(code, message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _unique(values, code, message):
    _require(len(values) == len(set(values)), code, message)


def _record_index(records):
    values = records.values() if isinstance(records, Mapping) else records
    result = {}
    for record in values:
        identity = record["artifact_id"]
        _require(identity not in result or result[identity] == record,
                 "identity_conflict", "One artifact identity has conflicting content")
        result[identity] = record
    return result


def _current(record):
    _require(record.get("current", True), "stale", "A proposal input is no longer current")


def _candidate(record):
    _require(record["kind"] == "candidate", "artifact_kind", "Expected a candidate version")
    _current(record)
    return HypothesisCandidate.model_validate(record["data"])


def _bound_materials(record):
    candidate = _candidate(record)
    bound = tuple(MaterialUse.model_validate(item) for item in record.get("bound_materials", ()))
    _require(len(bound) == len(candidate.material_uses), "unbound_condition",
             "Every material use requires program-bound source conditions")
    by_key = {item.key: item for item in bound}
    _require(len(by_key) == len(bound), "unbound_condition", "Duplicate bound material use")
    for use in candidate.material_uses:
        _require(use.key in by_key, "unbound_condition", "A material use lacks its source binding")
        original = by_key[use.key].model_dump(exclude={"original_conditions", "original_limitations"})
        _require(original == use.model_dump(), "unbound_condition", "Material content differs from its source binding")
    return by_key


def bind_materials(candidate, artifacts):
    """Copy full conditions from exact reviewed source versions, never author text."""
    candidate = HypothesisCandidate.model_validate(candidate)
    records = _record_index(artifacts)
    result = []
    for use in candidate.material_uses:
        _require(use.atom_id in records, "unbound_source", "The material atom is not authorized")
        atom = records[use.atom_id]
        _require(atom["kind"] == "atom", "artifact_kind", "Material use must bind a technical atom")
        _require(use.evidence_ids, "unbound_source", "Material use must identify reviewed evidence")
        _unique(use.evidence_ids, "unbound_source", "Evidence references must be unique")
        for identity in (use.atom_id, *use.evidence_ids):
            _require(identity in records, "unbound_source", "Material use cites unavailable evidence")
            record = records[identity]
            _current(record)
            _require(record.get("review_status") == "accepted", "unreviewed_evidence",
                     "Material use requires independently reviewed source evidence")
            # An atom repeated in evidence_ids must not bypass the evidence role's type check.
            if identity in use.evidence_ids:
                _require(record["kind"] in {"statement", "relation"}, "artifact_kind",
                         "Evidence must be a source statement or an evidence relation")
        _require(all(_text(value) for value in (*use.target_context, use.adaptation, use.claim)),
                 "incomplete_candidate", "Material use needs a target context, adaptation and bounded claim")
        _require(use.target_context, "incomplete_candidate", "Material target context cannot be empty")
        result.append(MaterialUse(**use.model_dump(),
            original_conditions=tuple(atom["data"]["conditions"]),
            original_limitations=tuple(atom["data"]["limitations"])))
    return tuple(result)


def _obligations(items):
    obligations = tuple(ValidationObligation.model_validate(item) for item in items)
    _unique([item.key for item in obligations], "validation_obligation", "Duplicate validation obligation")
    for item in obligations:
        _require(item.affected_ids and all(_text(value) for value in item.affected_ids),
                 "validation_obligation", "Validation must identify the affected scientific objects")
        _require(all(_text(value) for key, value in item.model_dump().items()
                     if key != "affected_ids"), "validation_obligation",
                 "Validation must specify observation, data, three outcomes and their consequences")
        outcomes = {_normal(item.support_rule), _normal(item.refutation_rule), _normal(item.uncertainty_rule)}
        _require(len(outcomes) == 3, "validation_obligation",
                 "Support, refutation and uncertainty need distinct interpretation rules")
    return {item.key: item for item in obligations}


def _assessment_obligations(item, obligations, affected):
    _unique(item.obligation_keys, "validation_obligation", "Duplicate obligation reference")
    _require(set(item.obligation_keys) <= obligations.keys(), "validation_obligation",
             "Assessment cites an undefined validation obligation")
    if item.judgment == "unknown":
        _require(item.obligation_keys, "validation_obligation", "Unknown conditions need a concrete validation obligation")
        linked = {identity for key in item.obligation_keys for identity in obligations[key].affected_ids}
        _require(set(affected) <= linked, "validation_obligation",
                 "The obligation must identify the unknown material use or directed pair")


def required_claim_locations(candidate):
    """Program-derived scientific fields; the reviewer supplies their meaning."""
    value = _candidate(candidate)
    return ("mechanism", *(f"predictions.{i}" for i in range(len(value.predictions))),
            *(f"material_uses.{i}.{field}" for i in range(len(value.material_uses))
              for field in ("claim", "adaptation")))


def early_required_criteria(candidate, assessment=None):
    """Every declared adaptation needs review, including a finding of no transfer.

    Applicability does not assert a combination contribution, require self-pairs,
    or create a validation obligation. Those remain scientific judgments.
    """
    if assessment is not None:
        assessment = CandidateAssessment.model_validate(assessment)
    if candidate is not None:
        uses = _candidate(candidate).material_uses
        bridge = any(_text(use.adaptation) or _text(use.claim) for use in uses)
    else:
        bridge = assessment is not None and bool(assessment.conditions)
    return (*EARLY_CORE_CRITERIA, *(("att-01",) if bridge else ()))


def _scientific_location(candidate, location):
    parts = _path(location, root_kind="candidate")
    value = candidate["data"]
    _require(parts and parts[0] not in _NON_SCIENTIFIC_FIELDS,
             "finding_binding", "A claim must identify scientific candidate content, not a title or identity")
    for part in parts:
        if isinstance(value, Mapping) and part in value:
            value = value[part]
        elif isinstance(value, (list, tuple)) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise FrameworkError("finding_binding", "Claim identifies an unavailable candidate field: " + location)
    _require(_text(value) and parts[-1] not in _NON_SCIENTIFIC_FIELDS,
             "finding_binding", "Claim locations must identify concrete scalar scientific fields")
    return ".".join(parts)


def _linked_obligations(keys, obligations, candidate_id, materials, scientific_ids=()):
    _require(keys, "validation_obligation", "A deferred duty or hypothesis requires a complete validation obligation")
    _unique(keys, "validation_obligation", "Duplicate validation obligation reference")
    _require(set(keys) <= obligations.keys(), "validation_obligation", "Unbound validation obligation")
    for key in keys:
        affected = set(obligations[key].affected_ids)
        _require(bool(affected.intersection({candidate_id, *scientific_ids}))
                 or bool(materials) and bool(affected.intersection(materials)),
                 "validation_obligation", "Validation must bind the inspected scientific version or its actual material use")


def _strict_rubrics(rubrics, findings, obligations, required, candidate_id, materials, *, early=True, scientific_ids=()):
    _require(rubrics is not None, "rubric_coverage", "Early scientific review requires the complete existing rubric")
    ids = [item.criterion_id for item in rubrics]
    _require(len(ids) == len(CRITERION_IDS) and set(ids) == set(CRITERION_IDS),
             "rubric_coverage", "All fourteen frozen criteria require stage-relative judgments exactly once")
    for item in rubrics:
        _require(_text(item.reason), "rubric_coverage", "Applicability, exclusion and deferral need a scientific reason")
        if item.criterion_id in required:
            _require(item.applicability == "applicable", "rubric_coverage",
                     "Current core scientific duties cannot be excluded or deferred: " + item.criterion_id)
        if item.applicability == "applicable":
            _require(item.artifact_ids and (not early or candidate_id in item.artifact_ids), "rubric_coverage",
                     "Scientific judgments must inspect their exact scientific content")
            if item.rating in {"not_met", "major_gap"}:
                _require(any(f.blocking and f.criterion_id == item.criterion_id for f in findings),
                         "finding_binding", "An unmet current-stage criterion requires a located blocking finding")
        if item.applicability == "deferred":
            _linked_obligations(item.obligation_keys, obligations, candidate_id, materials, scientific_ids)
        elif item.obligation_keys:
            _linked_obligations(item.obligation_keys, obligations, candidate_id, materials, scientific_ids)


def _validate_scientific_assessment(candidate, assessment, obligations):
    uses = {use.key for use in _candidate(candidate).material_uses}
    _strict_rubrics(assessment.rubrics, assessment.findings, obligations,
                   early_required_criteria(candidate, assessment), candidate["artifact_id"], uses)
    _require(assessment.claims is not None, "incomplete_assessment",
             "Scientific review must distinguish located facts, inferences and hypotheses")
    locations = []
    for claim in assessment.claims:
        location = _scientific_location(candidate, claim.location)
        locations.append(location)
        _require(set(claim.material_keys) <= uses, "unbound_condition", "Claim references a different material use")
        _unique(claim.material_keys, "unbound_condition", "Duplicate claim material reference")
        _unique(claim.evidence_ids, "incomplete_assessment", "Duplicate claim evidence reference")
        _require(_text(claim.reason) and claim.conditions and all(_text(x) for x in claim.conditions)
                 and claim.limitations and all(_text(x) for x in claim.limitations)
                 and _text(claim.experimental_basis) and _text(claim.source_independence),
                 "incomplete_assessment", "Each located claim needs conditions, experimental basis, limitations and source dependence")
        _require(claim.evidence_ids, "incomplete_assessment",
                 "Every claim needs inspected scientific premises; citations supporting a hypothesis are not proof of its outcome")
        if claim.kind == "hypothesis" or claim.obligation_keys:
            _linked_obligations(claim.obligation_keys, obligations, candidate["artifact_id"], set(claim.material_keys))
    _unique(locations, "incomplete_assessment", "Each scientific field receives one explicit claim assessment")
    _require(set(required_claim_locations(candidate)) <= set(locations), "incomplete_assessment",
             "Claim review must cover the mechanism, predictions and each material's claim and adaptation")
    contribution = assessment.contribution
    _require(contribution is not None and _text(contribution.knowledge_gain) and _text(contribution.reason),
             "incomplete_assessment", "Contribution needs an explicit knowledge increment relative to nearest work")
    _unique([item.source_id for item in contribution.nearest_work], "incomplete_assessment", "Nearest work cannot duplicate one source")
    for neighbour in contribution.nearest_work:
        _require(_text(neighbour.source_id) and neighbour.evidence_ids and _text(neighbour.commonality)
                 and _text(neighbour.difference) and _normal(neighbour.commonality) != _normal(neighbour.difference),
                 "incomplete_assessment", "Nearest work needs source-bound commonality and an explicit difference")
        _unique(neighbour.evidence_ids, "incomplete_assessment", "Duplicate nearest-work evidence reference")
        matched = [_scientific_location(candidate, item) for item in neighbour.candidate_locations]
        _unique(matched, "finding_binding", "Duplicate nearest-work location")
    if not contribution.nearest_work or contribution.needed_fact:
        _require(_text(contribution.needed_fact), "incomplete_assessment", "Missing nearest-work evidence must remain an explicit gap")
        _require(any(f.blocking and f.criterion_id == "prb-02" and f.required_action == "supplement"
                     for f in assessment.findings), "finding_binding",
                 "A nearest-work gap requires a blocking contribution finding and supplementation")
        _require(next(item for item in assessment.rubrics if item.criterion_id == "prb-02").rating
                 in {"not_met", "major_gap"}, "rubric_coverage", "Contribution cannot be adequate while its comparison evidence is missing")


def validate_assessment(candidate_record, assessment, *, strict=False):
    assessment = CandidateAssessment.model_validate(assessment)
    uses = _bound_materials(candidate_record)
    _require(assessment.candidate_id == candidate_record["artifact_id"], "version_mismatch",
             "Assessment must bind the exact candidate version")
    _require(_text(assessment.reason), "incomplete_assessment", "Assessment needs a scientific reason")
    condition_keys = [item.material_key for item in assessment.conditions]
    _require(len(condition_keys) == len(uses) and set(condition_keys) == set(uses),
             "condition_coverage", "Assessment must cover every material use exactly once")
    expected_pairs = {(left, right) for left in uses for right in uses if left != right}
    actual_pairs = [(item.from_key, item.to_key) for item in assessment.interactions]
    _require(len(actual_pairs) == len(expected_pairs) and set(actual_pairs) == expected_pairs,
             "interaction_coverage", "Assessment must cover every distinct directed material pair exactly once")
    obligations = _obligations(assessment.obligations)
    for item in assessment.conditions:
        _require(_text(item.reason), "incomplete_assessment", "Each condition judgment needs its own reason")
        _assessment_obligations(item, obligations, (item.material_key,))
    for item in assessment.interactions:
        _require(_text(item.reason), "incomplete_assessment", "Each directional judgment needs its own reason")
        _require(set(item.affected_conditions) <= set(uses[item.to_key].original_conditions),
                 "unbound_condition", "An interaction must reference the receiving use's original conditions")
        if item.judgment == "no_interaction":
            _require(not item.affected_conditions and not item.obligation_keys,
                     "interaction_conflict", "No-interaction cannot also declare affected conditions or unresolved obligations")
        _assessment_obligations(item, obligations, (item.from_key, item.to_key))
    _validate_findings(assessment.findings, {candidate_record["artifact_id"]})
    if strict:
        _validate_scientific_assessment(candidate_record, assessment, obligations)


def assessment_selectable(assessment, *, strict=False):
    """Admission needs this predicate AND validated coverage/current dependencies."""
    assessment = CandidateAssessment.model_validate(assessment)
    obligations = _obligations(assessment.obligations)
    for item in (*assessment.conditions, *assessment.interactions):
        if item.critical and item.judgment == "contradicted":
            return False
        affected = (item.material_key,) if hasattr(item, "material_key") else (item.from_key, item.to_key)
        _assessment_obligations(item, obligations, affected)
    if strict:
        if assessment.rubrics is None or assessment.claims is None or assessment.contribution is None:
            return False
        _strict_rubrics(assessment.rubrics, assessment.findings, obligations,
            early_required_criteria(None, assessment), assessment.candidate_id,
            {item.material_key for item in assessment.conditions})
        if any(item.applicability == "applicable" and item.rating in {"not_met", "major_gap"}
               for item in assessment.rubrics):
            return False
        if assessment.contribution.needed_fact or not assessment.contribution.nearest_work:
            return False
    return not any(finding.blocking for finding in assessment.findings)


def validate_comparison(comparison, candidate_records, assessment_records, *, strict=False):
    comparison = CandidateComparison.model_validate(comparison)
    candidates, assessments = _record_index(candidate_records), _record_index(assessment_records)
    _unique(comparison.candidate_ids, "comparison_coverage", "Comparison requires two distinct candidate versions")
    _unique(comparison.assessment_ids, "comparison_coverage", "Comparison requires two distinct assessments")
    _require(set(comparison.candidate_ids) == set(candidates) and set(comparison.assessment_ids) == set(assessments),
             "comparison_coverage", "Comparison must bind the exact supplied candidate and assessment versions")
    for candidate_id, assessment_id in zip(comparison.candidate_ids, comparison.assessment_ids):
        record = assessments[assessment_id]
        _current(record)
        _require(record["kind"] == "assessment", "artifact_kind", "Expected an independent candidate assessment")
        validate_assessment(candidates[candidate_id], record["data"], strict=strict)
    _require(all(_text(reason) for reason in comparison.reasons), "incomplete_comparison", "Comparison reasons cannot be blank")
    if comparison.preferred_candidate_id is not None:
        _require(comparison.preferred_candidate_id in candidates, "version_mismatch", "Preferred candidate is outside this comparison")
    if comparison.recommendation == "select":
        _require(comparison.preferred_candidate_id is not None, "incomplete_comparison", "Selection advice must name an exact candidate version")
        index = comparison.candidate_ids.index(comparison.preferred_candidate_id)
        _require(assessment_selectable(assessments[comparison.assessment_ids[index]]["data"], strict=strict),
                 "candidate_blocked", "A candidate with unresolved critical contradictions cannot be selected")
        _require(not any(item.blocking and item.artifact_id == comparison.preferred_candidate_id
                         for item in comparison.findings), "candidate_blocked",
                 "The comparison cannot recommend a candidate while retaining a blocking finding against it")
    _validate_findings(comparison.findings, set(candidates))


def require_actionable_review(draft):
    """New-loop submission completeness; the reviewer supplies every remedy."""
    if draft.kind == "check_candidate":
        assessment = draft.assessment
        judgments = {"condition:" + item.material_key: item for item in assessment.conditions}
        judgments.update({"interaction:" + item.from_key + "->" + item.to_key: item for item in assessment.interactions})
        linked = set()
        for finding in assessment.findings:
            _require(set(finding.judgment_keys) <= judgments.keys(), "unactionable_review", "Finding judgment_keys must name exact supplied condition/interaction keys")
            if finding.blocking and finding.artifact_id == assessment.candidate_id:
                linked.update(finding.judgment_keys)
        missing = [key for key, item in judgments.items() if item.critical and item.judgment == "contradicted" and key not in linked]
        _require(not missing, "unactionable_review", "Critical contradictions require located blocking findings, a minimum remedy and judgment_keys: " + ", ".join(missing))
    elif draft.kind == "compare_candidates":
        comparison = draft.comparison
        if comparison.recommendation in {"revise", "supplement"}:
            findings = [f for f in comparison.findings if f.blocking and f.artifact_id in comparison.candidate_ids]
            _require(bool(findings), "unactionable_review", "Revision/supplement advice requires blocking findings identifying the affected candidate, location and minimum remedy")
            if comparison.recommendation == "supplement":
                _require(any(f.required_action == "supplement" for f in findings), "unactionable_review", "Supplement advice requires an explicit missing-evidence finding")
    elif draft.kind == "review_proposal":
        for judgment in draft.review.rubrics:
            if judgment.applicability == "applicable" and judgment.rating in {"not_met", "major_gap"}:
                _require(any(f.blocking and f.criterion_id == judgment.criterion_id for f in draft.review.findings),
                    "unactionable_review", "Unmet current-stage criteria require blocking, located findings: " + judgment.criterion_id)


def validate_finding_locations(findings, records):
    """Check exact field paths only; the reviewer supplies the scientific claim."""
    for finding in findings:
        record = records.get(finding.artifact_id)
        _require(record is not None, "unactionable_review", "Finding must identify an actually delivered object: " + finding.key)
        for location in finding.locations:
            parts = _path(location, root_kind=record["kind"])
            value = record["data"]
            valid = bool(parts)
            for part in parts:
                if isinstance(value, dict) and part in value:
                    value = value[part]
                elif isinstance(value, (tuple, list)) and part.isdecimal() and int(part) < len(value):
                    value = value[int(part)]
                else:
                    valid = False
                    break
            _require(valid, "unactionable_review", "Finding " + finding.key + " names a missing field path: " + location)


def validate_method(candidate_record, method):
    method = MethodDesign.model_validate(method)
    uses = _bound_materials(candidate_record)
    _require(method.candidate_id == candidate_record["artifact_id"], "version_mismatch", "Method must use the selected exact candidate version")
    required = {condition for use in uses.values() for condition in use.original_conditions}
    _require(required <= set(method.conditions), "condition_transfer", "Method omitted original source conditions")
    _require(method.inputs and method.outputs, "incomplete_method", "Method needs explicit inputs and outputs")
    _require(all(_text(value) for value in (*method.inputs, *method.outputs, method.definition,
        method.intervention, method.control_difference, method.information_boundary, *method.conditions)),
        "incomplete_method", "Method definitions and boundaries cannot be blank")


def validate_plan(method_record, plan, obligations):
    plan = ValidationPlan.model_validate(plan)
    _current(method_record)
    _require(method_record["kind"] == "method", "artifact_kind", "Expected an exact Method version")
    method = MethodDesign.model_validate(method_record["data"])
    _require(plan.method_id == method_record["artifact_id"] and plan.candidate_id == method.candidate_id,
             "version_mismatch", "Plan must bind the exact Method and candidate versions")
    required, actual = _obligations(obligations), _obligations(plan.obligations)
    _require(required.keys() <= actual.keys() and all(actual[key] == item for key, item in required.items()),
             "obligation_transfer", "Plan must retain every unresolved obligation without changing its scientific content")
    for values in (plan.groups, plan.data_uses, plan.metrics, plan.stopping_rules, plan.interpretation_rules):
        _require(values and all(_text(value) for value in values), "incomplete_plan", "Plan requires complete comparison, measurement and interpretation definitions")
    _require(all(_text(value) for value in (plan.analysis_unit, plan.repetitions, plan.aggregation, plan.budget)),
             "incomplete_plan", "Plan must define analysis units, repetitions, aggregation and budget")


def _validate_findings(findings, allowed_ids):
    findings = tuple(ReviewFinding.model_validate(item) for item in findings)
    _unique([item.key for item in findings], "finding_binding", "Finding keys must be unique")
    for item in findings:
        _require(item.artifact_id in allowed_ids, "finding_binding", "Finding references an unauthorized artifact version")
        _require(_text(item.reason) and _text(item.required_change) and all(_text(path) for path in item.locations),
                 "finding_binding", "Finding needs original reasons, exact locations and the required change")
        _require(item.criterion_id is None or item.criterion_id in CRITERION_IDS,
                 "rubric_coverage", "Finding uses an unknown rubric criterion")
    return findings


def validate_review(review, allowed_artifact_ids, *, strict=False, obligations=(), candidate=None):
    review = ProposalReview.model_validate(review)
    allowed = set(allowed_artifact_ids)
    _require({review.candidate_id, review.method_id, review.plan_id} <= allowed,
             "version_mismatch", "Final review must bind authorized exact proposal versions")
    criteria = [item.criterion_id for item in review.rubrics]
    _require(len(criteria) == len(CRITERION_IDS) and set(criteria) == set(CRITERION_IDS),
             "rubric_coverage", "Final review must explicitly cover all fourteen frozen criteria exactly once")
    findings = _validate_findings(review.findings, allowed)
    finding_criteria = {item.criterion_id for item in findings}
    for item in review.rubrics:
        _require(_text(item.reason), "rubric_coverage", "Applicability and judgment require reasons, including deferral and non-applicability")
        _require(set(item.artifact_ids) <= allowed, "unread_artifact", "Rubric review cites unavailable artifact versions")
        if item.applicability == "applicable":
            _require(item.artifact_ids, "rubric_coverage", "Applicable judgments must identify inspected proposal content")
            if item.rating in {"not_met", "major_gap"}:
                _require(item.criterion_id in finding_criteria, "finding_binding",
                         "An unmet applicable criterion requires a specific located finding and required change")
    _unique(review.resolved_finding_keys, "finding_binding", "Resolved finding keys must be unique")
    if review.resolved_finding_keys:
        _require(review.resolution_evidence and all(_text(item) for item in review.resolution_evidence),
                 "finding_binding", "Independent resolution judgments require explicit evidence")
    if strict:
        _require(candidate is not None and candidate["artifact_id"] == review.candidate_id,
                 "version_mismatch", "Strict final review requires its actual candidate version")
        _strict_rubrics(review.rubrics, review.findings, _obligations(obligations),
            early_required_criteria(candidate), review.candidate_id,
            {use.key for use in _candidate(candidate).material_uses}, early=False,
            scientific_ids=(review.candidate_id, review.method_id, review.plan_id))


def _normal(value):
    return " ".join(value.split()).casefold() if isinstance(value, str) else value


_NON_SCIENTIFIC_FIELDS = frozenset({"title", "key", "artifact_id", "candidate_id", "method_id",
    "content_hash", "version", "status", "judgment", "label", "review_status", "task_id", "subject_id"})


def _differences(old, new, prefix=()):
    if hasattr(old, "model_dump"):
        old = old.model_dump()
    if hasattr(new, "model_dump"):
        new = new.model_dump()
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        result = set()
        for key in old.keys() | new.keys():
            if key not in _NON_SCIENTIFIC_FIELDS:
                result |= _differences(old.get(key), new.get(key), (*prefix, str(key)))
        return result
    if isinstance(old, (list, tuple)) and isinstance(new, (list, tuple)):
        result = set()
        for index in range(max(len(old), len(new))):
            result |= _differences(old[index] if index < len(old) else None,
                                   new[index] if index < len(new) else None, (*prefix, str(index)))
        return result
    return {prefix} if _normal(old) != _normal(new) else set()


def _path(value, *, root_kind=None):
    # Public locations accept dotted fields, bracket indices, or JSON pointers.
    value = value.strip()
    if value.startswith("/"):
        parts = tuple(part.replace("~1", "/").replace("~0", "~") for part in value[1:].split("/"))
    else:
        parts = tuple(part for part in re.sub(r"\[(\d+)\]", r".\1", value).split(".") if part)
    return parts[1:] if parts and parts[0] == root_kind else parts


def _overlap(left, right):
    return left[:len(right)] == right or right[:len(left)] == left


def validate_revision(old_payload, new_payload, revision, findings, *, root_kind=None):
    """Check changed locations and original objections; reviewer decides resolution."""
    revision = RevisionRecord.model_validate(revision)
    findings = _validate_findings(findings, set(revision.original_ids))
    by_key = {item.key: item for item in findings}
    _require(revision.original_ids and revision.finding_keys and revision.changed_locations,
             "revision_binding", "Revision must bind original versions, findings and exact changed locations")
    _unique(revision.original_ids, "revision_binding", "Revision original versions must be unique")
    _unique(revision.finding_keys, "revision_binding", "Revision findings must be unique")
    _require(set(revision.finding_keys) <= by_key.keys(), "revision_binding", "Revision cites an unknown original finding")
    _require(_text(revision.expected_resolution), "revision_binding", "Revision must explain how the actual change addresses the original finding")
    changes = _differences(old_payload, new_payload)
    _require(changes, "ineffective_revision", "Labels, IDs, titles and formatting alone cannot resolve a scientific finding")
    declared = tuple(_path(value, root_kind=root_kind) for value in revision.changed_locations)
    _require(all(path and any(_overlap(path, changed) for changed in changes) for path in declared),
             "revision_binding", "A declared changed location does not contain a scientific change")
    _require(all(any(_overlap(path, changed) for path in declared) for changed in changes),
             "revision_binding", "Revision omitted a scientific change from its declared locations")
    for key in revision.finding_keys:
        locations = tuple(_path(value, root_kind=root_kind) for value in by_key[key].locations)
        _require(any(_overlap(location, changed) for location in locations for changed in changes),
                 "ineffective_revision", "The actual change does not address the original finding's affected location")


def stage_obligations(work_kind):
    """Stage-scoped author obligations; complete coverage belongs to final review."""
    if work_kind in {"candidate", "revise_candidate", "check_candidate", "compare_candidates"}:
        criteria = _STAGES["candidate"]
    elif work_kind in {"method", "plan"}:
        criteria = _STAGES[work_kind]
    elif work_kind == "revise_proposal":
        criteria = tuple(dict.fromkeys((*_STAGES["method"], *_STAGES["plan"])))
    elif work_kind == "review_proposal":
        criteria = CRITERION_IDS
    else:
        raise FrameworkError("unsupported", "Unknown proposal work kind")
    by_id = {item["criterion_id"]: item for item in SPEC["criteria"]}
    return tuple(f"{identity}: {by_id[identity]['requirement']}" for identity in criteria)
