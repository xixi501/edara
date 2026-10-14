"""Deterministic scientific fixtures driven exclusively by actual model input.

No repository, profile name, evaluator truth or expected route is available to
this model. A generated interpretation depends on saved calculation reports.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re

from ..domain.contracts import FrameworkError
from ..domain.proposal import PROPOSAL_KINDS
from ..domain.study import STUDY_MODEL_KINDS
from ..domain.workspace import DecisionDraft
from .proposal_fake import (ProposalFakeModel, _records, _one, _assess,
                            _compare, _review, _revision_candidate, _finding)
from .science_fake import ScienceFakeModel, visible, _outputs, _readings


def _study_records(context, tools):
    return _records({**context, "artifacts": [*context.get("artifacts", []),
                                             *context.get("related_artifacts", [])]}, tools)


CPU_CODE = '''import json
import math
import sys

def main():
    with open(sys.argv[1], encoding="utf-8") as handle:
        payload = json.load(handle)
    parameters = payload["parameters"]
    coefficient = float(parameters["coefficient"])
    center = float(parameters["calibration_center"])
    groups = payload["groups"]
    rows = []
    for dataset in payload["datasets"]:
        values = [float(value) for value in dataset["observations"]]
        if not values or not all(math.isfinite(value) for value in values):
            raise ValueError("Each dataset requires finite observations")
        mean = math.fsum(values) / len(values)
        shrunk = coefficient * mean + (1.0 - coefficient) * center
        for repetition in range(payload["repetitions"]):
            rows.append({"unit_id": dataset["unit_id"], "group": groups[0], "value": mean, "value_unit": "scalar", "repetition": repetition})
            rows.append({"unit_id": dataset["unit_id"], "group": groups[1], "value": shrunk, "value_unit": "scalar", "repetition": repetition})
    with open(sys.argv[2], "w", encoding="utf-8") as handle:
        json.dump({"observations": rows}, handle, allow_nan=False, sort_keys=True)

if __name__ == "__main__":
    main()
'''

def _required(requirements, names):
    missing = [name for name in names if name not in requirements]
    if missing:
        raise FrameworkError("scientific_gap", "Executable definitions are missing: " + ", ".join(missing))
    return {name: deepcopy(requirements[name]) for name in names}


def _parameters(candidate):
    text = candidate["data"]["mechanism"] + " " + " ".join(
        use["adaptation"] for use in candidate["data"]["material_uses"])
    values = {}
    for name in ("coefficient", "calibration_center"):
        found = re.findall(r"\b" + name + r"=(-?\d+(?:\.\d+)?)", text)
        if not found or len(set(found)) != 1:
            raise FrameworkError("scientific_gap", f"Candidate must define one exact {name}")
        values[name] = float(found[0])
    return values


def _obligation(candidate_id, material_key, probability=False):
    if probability:
        return {"key": "verify_centered_applicability", "affected_ids": [material_key],
            "condition": "The authorized context can inform this item without revealing evaluator-only outcomes or other conditions' private returns.",
            "observation": "Measure paired Brier loss on independent items; aggregate subjects and rounds within item.",
            "support_rule": "The paired Brier improvement interval lies above the positive practical threshold.",
            "refutation_rule": "The paired Brier improvement interval lies below the negative practical threshold.",
            "uncertainty_rule": "The interval overlaps thresholds or the number of independent items is insufficient.",
            "data_or_control": "The same item with a constant baseline versus the declared authorized contextual prompt.",
            "failure_impact": f"The bounded contextual-probability claim for {candidate_id} remains unresolved or contradicted in this protocol.",
            "stop_or_revise": "Keep the actual requests and negative results; any scientific prompt change requires the original revision allowance."}
    return {"key": "verify_centered_applicability", "affected_ids": [material_key],
        "condition": "The frozen shrinkage center must be relevant to the target distribution; this is not established by a source report.",
        "observation": "Evaluate paired squared error on independent held-out datasets, with truth available only to the evaluator.",
        "support_rule": "The confidence interval lies above the positive practical-effect threshold.",
        "refutation_rule": "The confidence interval lies below the negative practical-effect threshold.",
        "uncertainty_rule": "The interval overlaps either threshold, or the independent data are insufficient.",
        "data_or_control": "Identical datasets for the unshrunk and fixed-shrinkage estimators; calibration data separate from evaluation.",
        "failure_impact": f"The applicability claim of {candidate_id} remains unknown or is contradicted in this measured distribution.",
        "stop_or_revise": "Preserve the result and revise only the affected adaptation using the inherited quota and fresh validation data."}


def _candidate(package, records):
    atoms = [r for r in records if r["kind"] == "atom" and r.get("review_status") == "accepted"
             and r.get("current", True)]
    if not atoms:
        raise FrameworkError("insufficient_evidence", "Mean-estimation design requires a reviewed source atom")
    atom = atoms[0]
    evidence = [r["artifact_id"] for r in records if r["kind"] in {"statement", "relation"}
                and r.get("review_status") == "accepted" and r.get("current", True)]
    if not evidence:
        raise FrameworkError("insufficient_evidence", "Mean-estimation design requires reviewed evidence")
    brief = package["design_brief"].lower()
    if "probability" in package["problem"]["research_object"].lower():
        baseline = "fixed probability 0.5" in brief
        mechanism = ("Fixed probability 0.5 without additional prompt context." if baseline else
                     "Use authorized visible arithmetic propositions to report bounded probabilities in [0,1].")
        return {"title": "Constant probability" if baseline else "Authorized contextual probability",
            "mechanism": mechanism, "target_context": package["problem"]["scope"],
            "predictions": ["Authorized contextual probabilities reduce paired Brier loss relative to constant probability 0.5."],
            "falsifiers": ["The independent paired Brier contrast is reliably negative."],
            "alternative_explanations": ["Unequal visible context or leaked evaluator outcomes could explain a measured difference."],
            "scope": package["problem"]["scope"], "material_uses": [{"key": "probability_context",
                "atom_id": atom["artifact_id"], "evidence_ids": evidence,
                "target_context": package["problem"]["scope"],
                "adaptation": mechanism + " Only the explicitly permitted item, condition context and round history enter a Subject request.",
                "claim": "The authorized context may reduce Brier loss on this local protocol; no real-model performance is established."}]}
    coefficient = 1.0 if "unshrunk sample mean" in brief or "fixed probability 0.5" in brief else 0.5
    mechanism = f"Fixed shrinkage estimator: coefficient={coefficient}; calibration_center=0.0."
    adaptation = (f"Estimate each independent dataset using coefficient={coefficient}; calibration_center=0.0. "
                  "The center is fixed before evaluation; evaluator outcomes are unavailable to the estimator.")
    return {"title": "Source-centered shrinkage" if coefficient == 0.5 else "Conservative unshrunk mean",
        "mechanism": mechanism, "target_context": package["problem"]["scope"],
        "predictions": ["Paired mean squared error improvement exceeds the prespecified meaningful threshold only where the center is applicable."],
        "falsifiers": ["The independent paired error improvement is reliably negative in the target distribution."],
        "alternative_explanations": ["A favorable source center, unequal data or evaluator information leakage could explain an apparent gain."],
        "scope": package["problem"]["scope"],
        "material_uses": [{"key": "shrinkage", "atom_id": atom["artifact_id"], "evidence_ids": evidence,
            "target_context": package["problem"]["scope"], "adaptation": adaptation,
            "claim": "A fixed shrinkage rule may lower mean squared error; shifted target applicability remains to be tested."}]}


def _assessment(candidate, records, package):
    assessment = _assess(candidate, records, package)
    # Source faithfulness is established separately. Target performance is an
    # explicitly unknown scientific condition until actual evaluation.
    probability = "probabilit" in candidate["data"]["mechanism"].lower()
    assessment["obligations"] = [_obligation(candidate["artifact_id"], use["key"], probability)
                                 for use in candidate["data"]["material_uses"]]
    for condition in assessment["conditions"]:
        if condition["judgment"] != "contradicted":
            condition.update(judgment="unknown", obligation_keys=["verify_centered_applicability"],
                reason=("Source prompt findings do not establish the target protocol's Brier contrast; paired item evaluation is required." if probability else
                        "Source-centered performance does not establish the target distribution's error contrast; the paired held-out experiment is required."))
    prior = [f for r in records if r["kind"] in {"result_review", "revision"}
             for f in r["data"].get("findings", [])]
    params = _parameters(candidate) if "coefficient=" in candidate["data"]["mechanism"] else None
    if params and params["calibration_center"] != 0.0:
        resolved = [f["key"] for f in prior if f["key"] == "target_center_applicability"]
        assessment["resolved_finding_keys"] = list(dict.fromkeys([*assessment["resolved_finding_keys"], *resolved]))
        if resolved:
            assessment["resolution_evidence"] = [candidate["artifact_id"]]
        assessment["findings"] = [f for f in assessment["findings"] if f["key"] not in resolved]
    return assessment


def _method(candidate):
    probability = "probabilit" in candidate["data"]["mechanism"].lower()
    return {"candidate_id": candidate["artifact_id"],
        "inputs": (["Item prompt, whitelisted condition context, subject and explicit round history."] if probability else
                   ["Independent dataset IDs and observation vectors; frozen estimator parameters."]),
        "outputs": (["One probability for each item, group, subject, repetition and round; no evaluator outcome."] if probability else
                    ["One estimate for each group, dataset and declared repetition; no evaluator outcomes."]),
        "definition": candidate["data"]["mechanism"] + " " + " ".join(u["adaptation"] for u in candidate["data"]["material_uses"]),
        "intervention": "Provide the explicitly allowed contextual probability prompt." if probability else "Apply the fixed shrinkage transformation to the sample mean.",
        "control_difference": "Baseline requests a constant probability 0.5 for the same item." if probability else "Baseline is the sample mean of the identical dataset without shrinkage.",
        "information_boundary": ("Use only whitelisted item prompt, authorized condition context and explicit same-condition history; evaluation truth is available only to the separate evaluator." if probability else
                                 "Use only dataset observations and predeclared calibration; evaluation truth is available only to the separate evaluator."),
        "conditions": list(dict.fromkeys(c for u in candidate["bound_materials"] for c in u["original_conditions"])),
        "preparation": ["Freeze items, conditions, subjects, rounds and history access before sending requests." if probability else
                        "Freeze coefficient, center, dataset allocation, independent-unit analysis and evaluator resource separation."]}


def _plan(method, records, package):
    obligations = next((r["data"]["obligations"] for r in records if r["kind"] == "assessment"
                        and r["data"]["candidate_id"] == method["data"]["candidate_id"]), [])
    problem = package["problem"]
    probability = "probability" in problem["research_object"].lower()
    threshold_sentence = next((s for s in problem["success_conditions"] if "normal interval" in s), None)
    if threshold_sentence is None:
        raise FrameworkError("scientific_gap", "Validation Plan lacks a specified interval and practical-effect threshold")
    return {"candidate_id": method["data"]["candidate_id"], "method_id": method["artifact_id"],
        "groups": ["baseline", "candidate"], "data_uses": [method["data"]["information_boundary"],
            "Pair groups on identical independent datasets; reserve fresh datasets for any revised scientific confirmation."],
        "analysis_unit": "One independent item; subjects, rounds and repeated requests are aggregated within item." if probability else "One independent dataset; records and repeated executions do not increase independent sample size.",
        "metrics": ["Brier loss: paired baseline squared probability error minus candidate squared probability error."] if probability else ["Mean squared error: paired baseline squared error minus candidate squared error."],
        "repetitions": "One declared request per item, group, subject and round; recovery does not add scientific samples." if probability else "One declared estimator evaluation per group and independent dataset; recovery does not add repetitions.",
        "aggregation": ("Average subjects and rounds within item first; then average paired improvements across items. " if probability else "Average repetitions within dataset first; then average paired improvements across datasets. ") + threshold_sentence,
        "parameters": [method["data"]["definition"], "Missing pairs, duplicate identities, nonfinite values and inconsistent units invalidate the analysis."],
        "budget": ("Only the exact local HTTP fixture endpoint; each request shares campaign budget and account limits with conservative unknown reservations." if probability else
                   "A bounded CPU experiment: at most 1 CPU, 512 MiB, 64 processes and 120 seconds; synthetic fees share the campaign allowance."),
        "stopping_rules": ["Stop on invalid data or failed independent recomputation.", "Preserve negative results and use inherited scientific revision limits."],
        "interpretation_rules": ["Positive requires interval lower bound above the practical threshold; negative requires upper bound below its negative; otherwise inconclusive."],
        "obligations": obligations, "experiment_status": "not_run"}


def _result_finding_coverage(review, records, package):
    """Check experiment feedback against the actual revised design and review.

    Resolving a design objection does not establish a positive result for the
    new candidate or withdraw the old negative observation.
    """
    by_id = {r["artifact_id"]: r for r in records}
    candidate = by_id[review["candidate_id"]]
    method, plan = by_id[review["method_id"]], by_id[review["plan_id"]]
    history = set(package.get("historical_artifact_ids", ()))
    prior = [(r, f) for r in records if r["kind"] == "result_review"
             and (not history or r["artifact_id"] in history)
             for f in r["data"].get("findings", ()) if f["blocking"]]
    assessment = next((r for r in records if r["kind"] == "assessment" and r.get("current", True)
                       and r["data"]["candidate_id"] == candidate["artifact_id"]), None)
    for origin, finding in prior:
        key = finding["key"]
        resolved = False
        old = by_id.get(finding["artifact_id"])
        if (key == "target_center_applicability" and old is not None and old["kind"] == "candidate"
                and assessment is not None and origin["data"].get("verdict") == "accepted"
                and origin["data"].get("scientific_observation") == "negative"):
            match = re.search(r"calibration_center=(-?\d+(?:\.\d+)?)", finding["required_change"])
            previous, current = _parameters(old), _parameters(candidate)
            check = assessment["data"]
            obligations = {o["key"]: o for o in check["obligations"]}
            unknowns = [c for c in check["conditions"] if c["judgment"] == "unknown"]
            resolved = bool(match and current["calibration_center"] == float(match.group(1))
                and previous["calibration_center"] != current["calibration_center"]
                and old["data"]["mechanism"] != candidate["data"]["mechanism"]
                and old["data"]["scope"] != candidate["data"]["scope"]
                and all(before["adaptation"] != after["adaptation"]
                        and "independent calibration sample" in after["adaptation"].lower()
                        for before, after in zip(old["data"]["material_uses"], candidate["data"]["material_uses"]))
                and key in check.get("resolved_finding_keys", ())
                and candidate["artifact_id"] in check.get("resolution_evidence", ())
                and not any(f["blocking"] for f in check["findings"])
                and not any(c["judgment"] == "contradicted" and c.get("critical", True)
                            for c in (*check["conditions"], *check["interactions"]))
                and unknowns and all(c["obligation_keys"] and all(o in obligations for o in c["obligation_keys"])
                                     for c in unknowns)
                and all(o in plan["data"]["obligations"] for o in obligations.values())
                and any("fresh" in item.lower() and any(term in item.lower() for term in ("validation", "confirmation"))
                        for item in plan["data"]["data_uses"])
                and candidate["data"]["mechanism"] in method["data"]["definition"]
                and all(u["adaptation"] in method["data"]["definition"] for u in candidate["data"]["material_uses"])
                and not any(f["blocking"] and f["key"] == key for f in review["findings"]))
        if resolved:
            review["resolved_finding_keys"] = list(dict.fromkeys([*review["resolved_finding_keys"], key]))
            review["resolution_evidence"] = list(dict.fromkeys([*review["resolution_evidence"],
                origin["artifact_id"], old["artifact_id"], candidate["artifact_id"], assessment["artifact_id"],
                method["artifact_id"], plan["artifact_id"]]))
        else:
            review["resolved_finding_keys"] = [value for value in review["resolved_finding_keys"] if value != key]
            if not any(f["key"] == key for f in review["findings"]):
                review["findings"].append({**finding, "reason": "Independent final review cannot establish the required substantive resolution: " + finding["reason"]})
        for rubric in review["rubrics"]:
            if rubric["criterion_id"] == finding.get("criterion_id"):
                if not resolved:
                    rubric["rating"] = "major_gap"
                rubric["reason"] += (" The changed center has an independent candidate assessment and a fresh-validation obligation; the original negative result remains valid."
                                     if resolved else " The original experimental finding remains unresolved in this exact proposal.")
    return review


def _proposal(kind, records, package):
    result = {"kind": kind, "text": "Define and independently assess a bounded paired mean-estimation study without claiming any experiment has run."}
    if kind == "candidate":
        result["candidate"] = _candidate(package, records)
    elif kind == "check_candidate":
        result["assessment"] = _assessment(_one(records, "candidate"), records, package)
    elif kind == "compare_candidates":
        compared = _compare(records, package)
        eligible = [r for r in records if r["kind"] == "candidate" and r.get("current", True)
                    and r["artifact_id"] in compared["candidate_ids"]]
        preferred = next((r for r in eligible if ("coefficient=" in r["data"]["mechanism"] and _parameters(r)["coefficient"] == 0.5)
                          or "authorized visible arithmetic" in r["data"]["mechanism"].lower()), None)
        if preferred and compared["recommendation"] == "select":
            compared["preferred_candidate_id"] = preferred["artifact_id"]
            compared["reasons"].append("The nontrivial authorized intervention directly tests the stated research question; the conservative alternative coincides with the baseline.")
        result["comparison"] = compared
    elif kind == "method":
        result["method"] = _method(_one(records, "candidate"))
    elif kind == "plan":
        result["plan"] = _plan(_one(records, "method"), records, package)
    elif kind == "review_proposal":
        review = _review(records, package)
        for criterion in review["rubrics"]:
            criterion["reason"] = ("Checked the candidate's fixed coefficient and center, paired dataset comparison, evaluator-only truth, "
                "independent-unit aggregation, frozen interpretation, resource limits and explicit future validation for this criterion. "
                + criterion["criterion_id"])
        review = _result_finding_coverage(review, records, package)
        result["review"] = review
    elif kind == "revise_candidate":
        old = _revision_candidate(records, package)
        findings = [f for r in records if r["kind"] in {"result_review", "revision", "assessment", "comparison"}
                    for f in r["data"].get("findings", []) if f["artifact_id"] == old["artifact_id"]]
        findings.extend(package.get("dependency_findings", []))
        text = " ".join(f["required_change"] for f in findings)
        match = re.search(r"calibration_center=(-?\d+(?:\.\d+)?)", text)
        if not match:
            raise FrameworkError("scientific_gap", "Candidate repair needs an authorized independent calibration center")
        center = float(match.group(1))
        candidate = deepcopy(old["data"])
        candidate["mechanism"] = re.sub(r"calibration_center=-?\d+(?:\.\d+)?", f"calibration_center={center}", candidate["mechanism"])
        candidate["scope"] = ["Target setting represented by an independent calibration sample; fresh validation is required."]
        candidate["target_context"] = candidate["scope"]
        for use in candidate["material_uses"]:
            use["adaptation"] = re.sub(r"calibration_center=-?\d+(?:\.\d+)?", f"calibration_center={center}", use["adaptation"])
            use["adaptation"] += " The new center is estimated solely from the authorized independent calibration sample."
            use["target_context"] = candidate["scope"]
            use["claim"] = "Calibration-centered shrinkage may reduce paired error in fresh target data; the original zero-centered negative result remains valid."
        result.update(candidate=candidate, revision={"original_ids": [old["artifact_id"]],
            "finding_keys": list(dict.fromkeys(f["key"] for f in findings)),
            "changed_locations": ["mechanism", "scope", "target_context", "material_uses.0.adaptation", "material_uses.0.target_context", "material_uses.0.claim"],
            "new_evidence_ids": [], "expected_resolution": "Change the actual fixed center using independent calibration, retain the negative result, and recheck the unknown applicability using fresh validation."})
    elif kind == "revise_proposal":
        candidate, old_method, old_plan = _one(records, "candidate"), _one(records, "method"), _one(records, "plan")
        method = _method(candidate)
        plan = _plan({**old_method, "data": method}, records, package)
        findings = [f for r in records if r["kind"] in {"result_review", "proposal_review", "revision"}
                    for f in r["data"].get("findings", [])]
        result.update(method=method, plan=plan, revision={"original_ids": [old_method["artifact_id"], old_plan["artifact_id"]],
            "finding_keys": list(dict.fromkeys(f["key"] for f in findings)),
            "changed_locations": ["method.definition", "plan.parameters", "plan.data_uses"],
            "new_evidence_ids": [], "expected_resolution": "Propagate the reviewed candidate's actual definition and reserve fresh validation; independent re-review remains required."})
    return "ProposalDraft", result


def _specifications(records, package):
    req = package["execution_requirements"]
    method, plan = _one(records, "method"), _one(records, "plan")
    required = _required(req, ("backend", "purpose", "groups", "independent_unit", "repetitions",
        "random_streams", "data_resource_ids", "data_allocation", "limits", "stopping_rules"))
    parameters = _required(req, ("coefficient", "calibration_center"))
    candidate = next((r for r in records if r["kind"] == "candidate" and r["artifact_id"] == method["data"]["candidate_id"]), None)
    if candidate and req["backend"] == "docker":
        parameters = _parameters(candidate)
    spec = {**required, "method_id": method["artifact_id"], "plan_id": plan["artifact_id"], "parameters": parameters}
    if req["backend"] == "http_fixture":
        spec["parameters"]["subject_protocol"] = _required(req, ("subject_protocol",))["subject_protocol"]
        protocol = req["subject_protocol"]
        spec["parameters"].update(subjects=protocol["subjects"], rounds=protocol["rounds"],
            history="same_condition_previous_rounds" if protocol.get("allowed_history") else "none")
    analysis = _required(req, ("estimand", "metric", "value_unit", "direction", "baseline_group", "candidate_group", "pairing_keys",
        "aggregation", "missing_rule", "exclusion_rules",
        "interval_method", "confidence", "meaningful_effect", "minimum_units", "interpretation_rules"))
    analysis["independent_unit"] = _required(req, ("analysis_independent_unit",))["analysis_independent_unit"]
    return spec, analysis


def _implementation(records, package, repair=False):
    method, plan = _one(records, "method"), _one(records, "plan")
    req = package["execution_requirements"]
    api = req["backend"] == "http_fixture"
    if api:
        subject = req["subject_protocol"]
        protocol = {"subjects": subject["subjects"], "rounds": subject["rounds"],
            "history": "same_condition_previous_rounds" if subject.get("allowed_history") else "none",
            "conditions": subject["conditions"],
            "request_fields": ["item_id", "prompt", "condition", "repetition", "subject", "round", "context", "history"]}
        return {"method_id": method["artifact_id"], "plan_id": plan["artifact_id"],
            "files": [{"path": "protocol.json", "text": json.dumps(protocol, sort_keys=True, separators=(",", ":"))}],
            "entrypoint": "protocol.json", "dependencies": [],
            "input_contract": {"type": "object", "required": ["subject_items", "groups", "repetitions"],
                "private_fields_forbidden": ["truth", "evaluator_truth", "reference"]},
            "output_contract": {"type": "object", "required": ["observations"],
                "record_required": ["unit_id", "group", "value", "value_unit", "repetition"]}}
    text = CPU_CODE if repair else req.get("starter_code", CPU_CODE)
    return {"method_id": method["artifact_id"], "plan_id": plan["artifact_id"],
        "files": [{"path": "main.py", "text": text}], "entrypoint": "main.py", "dependencies": [],
        "input_contract": {"type": "object", "required": ["datasets", "parameters", "groups", "repetitions"],
            "private_fields_forbidden": ["truth", "evaluator_truth", "reference"]},
        "output_contract": {"type": "object", "required": ["observations"],
            "record_required": ["unit_id", "group", "value", "value_unit", "repetition"]}}


def _implementation_review(records):
    spec, analysis, implementation = (_one(records, name) for name in ("experiment_spec", "analysis_spec", "implementation"))
    code = "\n".join(f["text"] for f in implementation["data"]["files"])
    findings = []
    if spec["data"]["backend"] == "http_fixture":
        try:
            protocol = json.loads(code)
            parameters = spec["data"]["parameters"]
            if any(protocol.get(name) != parameters.get(name) for name in ("subjects", "rounds", "history")):
                raise ValueError("Subject schedule changed")
            if protocol.get("conditions") != parameters["subject_protocol"]["conditions"]:
                raise ValueError("Condition context changed")
            if protocol.get("request_fields") != ["item_id", "prompt", "condition", "repetition", "subject", "round", "context", "history"]:
                raise ValueError("Subject request whitelist changed")
        except (ValueError, KeyError, TypeError):
            findings.append(_finding(implementation["artifact_id"], "subject_protocol_mismatch", ["files.protocol.json"],
                "The implementation protocol differs from the frozen Subject schedule or request whitelist.",
                "Bind the exact approved subjects, rounds, history, condition context and request fields before any send.", "dat-02"))
    if "raise RuntimeError('Input adapter" in code:
        findings.append(_finding(implementation["artifact_id"], "input_adapter_missing", ["files.main.py"],
            "The supplied input adapter raises before producing any declared observation.",
            "Implement the declared dataset JSON adapter and paired estimator without changing the scientific definitions.", "res-02"))
    elif spec["data"]["backend"] == "docker":
        if 'dataset["samples"]' in code:
            findings.append(_finding(implementation["artifact_id"], "input_observation_key", ["files.main.py"],
                "The implementation reads samples, while the reviewed input contract supplies observations.",
                "Change only the dataset input key to observations; preserve estimator and analysis definitions.", "res-02"))
        elif 'json.dump({"records": rows}' in code:
            findings.append(_finding(implementation["artifact_id"], "output_observation_key", ["files.main.py"],
                "The implementation emits records, while the reviewed output contract requires observations.",
                "Change only the emitted result key to observations; preserve all numerical calculations.", "res-02"))
        elif "not all(math.isfinite(value) for value in values)" not in code:
            findings.append(_finding(implementation["artifact_id"], "finite_input_guard", ["files.main.py"],
                "The implementation does not check nonfinite input values required by the data contract.",
                "Restore the finite input guard without changing accepted finite-data behavior.", "res-02"))
    if not implementation["data"]["input_contract"].get("private_fields_forbidden"):
        findings.append(_finding(implementation["artifact_id"], "evaluator_information_boundary", ["input_contract"],
            "The input contract fails to exclude evaluator-only truth.", "Exclude truth and reference implementation from the actual execution input.", "dat-02"))
    return {"spec_id": spec["artifact_id"], "analysis_spec_id": analysis["artifact_id"],
        "implementation_id": implementation["artifact_id"], "verdict": "rejected" if findings else "accepted",
        "coverage": ["method", "plan", "groups", "information_boundary", "analysis_unit", "metrics", "resources", "validation_obligations"],
        "findings": findings, "reason": "Checked exact reviewed definitions, estimator input/output, paired unit identities and evaluator separation before any study execution."}


def _reports(records):
    return tuple(_one(records, name) for name in ("experiment_result", "analysis_result", "verification"))


def _interpretation(records):
    result, analysis, verification = _reports(records)
    data, checked = analysis["data"], verification["data"]
    usable = data["data_status"] == "valid" and checked["status"] == "verified"
    observation = data["scientific_observation"] if usable else "not_assessable"
    return {"result_id": result["artifact_id"], "analysis_id": analysis["artifact_id"],
        "verification_id": verification["artifact_id"],
        "claims": [f"The recorded paired independent-unit calculation is {observation}; its estimate is {data.get('estimate')} from {data['n']} units."],
        "limitations": ["This conclusion applies only to the frozen measured distribution and declared information boundary.",
                        "A failure to demonstrate improvement is not proof that every possible effect is absent."],
        "reason": "Interpret only the immutable raw-result calculation and independently computed verification; preserve all four status dimensions."}


def _result_review(records, package):
    result, analysis, verification = _reports(records)
    data, checked = analysis["data"], verification["data"]
    usable = data["data_status"] == "valid" and checked["status"] == "verified"
    observation = data["scientific_observation"] if usable else "not_assessable"
    findings, action = [], "stop"
    candidate = next((r for r in records if r["kind"] == "candidate" and r.get("current", True)), None)
    req = package["execution_requirements"]
    if result["data"]["execution_status"] == "failed":
        implementation = _one(records, "implementation")
        findings.append(_finding(implementation["artifact_id"], "execution_implementation_failure", ["files"],
            "The recorded execution failed; no scientific contrast can be inferred from an exit failure.",
            "Repair the implementation using the actual retained diagnostic, without changing the frozen method, data or analysis definitions.", "res-02"))
        action = "repair_implementation"
    elif checked["status"] == "mismatch":
        findings.append(_finding(analysis["artifact_id"], "independent_recomputation_mismatch", ["units", "estimate"],
            "The independent raw-data recomputation disagrees with the primary calculation.",
            "Repair only the calculation implementation and recompute on the same saved observations.", "ana-01"))
        action = "reanalyze"
    elif observation == "negative" and candidate and "coefficient=" in candidate["data"]["mechanism"] and _parameters(candidate)["calibration_center"] == 0.0:
        center = req.get("available_calibration_center")
        change = (f"Use authorized independent calibration_center={float(center)} and fresh validation data; retain the original negative result."
                  if center is not None else "Obtain an authorized independent calibration center and then validate the revised adaptation on fresh data.")
        findings.append(_finding(candidate["artifact_id"], "target_center_applicability", ["mechanism", "material_uses.0.adaptation", "scope"],
            "The verified paired error contrast is negative; the zero-centered source adaptation does not deliver the predicted gain in this target distribution.", change, "dat-01"))
        action = "revise_candidate" if center is not None else "stop"
    elif data["data_status"] != "valid" or checked["status"] in {"unsupported", "incomplete"}:
        findings.append(_finding(analysis["artifact_id"], "result_not_assessable", ["data_status"],
            "Data validity or required independent verification is insufficient to make a scientific judgment.",
            "Preserve the diagnostic and resolve the concrete data or verification gap before claiming a contrast.", "val-01"))
    if req.get("exploratory_request") and not package.get("result_informed_analysis", False) and usable:
        action = "reanalyze"
    return {"result_id": result["artifact_id"], "analysis_id": analysis["artifact_id"],
        "verification_id": verification["artifact_id"], "verdict": "accepted" if usable else "insufficient",
        "scientific_observation": observation, "findings": findings, "recommended_action": action,
        "reason": "Review the measured claim independently of execution success; a valid negative result is scientifically reviewable and remains in the history."}


class StudyFakeModel(ProposalFakeModel):
    @property
    def _llm_type(self):
        return "edara-framework-study-fake-v5"

    @staticmethod
    def _decision(payload):
        legal = payload["legal_actions"]
        # The Kernel has already bound exact artifacts and inherited quotas.
        # Authoritative result facts determine which of these tasks can exist.
        for kind in ("review_result", "repair_implementation", "reanalyze", "analyze", "review_implementation",
                     "implement", "specify_experiment", "execute_experiment"):
            choice = next((a for a in legal if a.get("action") == "dispatch" and (
                a.get("work_kind") == kind or any(t["work_kind"] == kind for t in a.get("assignments", [])))), None)
            if choice:
                return {**{k: v for k, v in choice.items() if k in DecisionDraft.model_fields},
                        "reason": f"The saved reviewed definitions or actual result reports authorize {kind}; retain exact identities and unresolved scientific conditions."}
        return ProposalFakeModel._decision(payload)

    @staticmethod
    def _science_worker(messages):
        prompt, context, tools = visible(messages)
        kind, package = prompt.get("work_kind"), context.get("package", {})
        records = _study_records(context, tools)
        if kind not in STUDY_MODEL_KINDS and kind not in PROPOSAL_KINDS:
            name, draft = ScienceFakeModel._science_worker(messages)
            readings = _readings(context, tools)
            text = "\n\n".join(r["text"] for r in readings.values())
            phrase = "Method M uses fixed coefficient 0.5 shrinkage of the sample mean toward zero."
            probability_phrase = "Method M uses visible arithmetic propositions to report bounded probabilities."
            if name == "ScienceDraft" and kind == "extract" and phrase in text and draft.get("atoms"):
                draft["atoms"][0].update(mechanism=phrase,
                    effect="Mean squared error decreases in the source-centered setting; target shift is untested.",
                    limitations=["The reduction is not guaranteed after distribution shift away from the fixed center."])
            elif name == "ScienceDraft" and kind == "extract" and probability_phrase in text and draft.get("atoms"):
                draft["atoms"][0].update(mechanism=probability_phrase,
                    effect="Authorized visible context improves Brier loss in the explicitly reported local protocol.",
                    limitations=["This protocol does not establish real Subject performance or access to evaluator outcomes."])
            return name, draft
        if not _outputs(tools, "read_artifact") and records:
            return "read_artifact", {"artifact_id": records[0]["artifact_id"]}
        readings = _readings(context, tools)
        if not _outputs(tools, "read_span") and readings:
            return "read_span", {"span_id": next(iter(readings))}
        if kind in PROPOSAL_KINDS:
            return _proposal(kind, records, package)
        result = {"kind": kind, "text": "Use exact reviewed definitions and retained computation reports; preserve original observations and uncertainty."}
        if kind == "specify_experiment":
            result["spec"], result["analysis_spec"] = _specifications(records, package)
        elif kind == "implement":
            result["implementation"] = _implementation(records, package)
        elif kind == "review_implementation":
            result["implementation_review"] = _implementation_review(records)
        elif kind in {"analyze", "reanalyze"}:
            result["interpretation"] = _interpretation(records)
            if kind == "reanalyze":
                # Posthoc authorization binds one frozen original analysis.
                # Its scientific application can be stale while its exact
                # historical definition remains available for a new version.
                originals = [record for record in records if record["kind"] == "analysis_spec"]
                if len(originals) != 1:
                    raise FrameworkError("invalid_prompt", "Posthoc analysis requires one exact authorized original specification")
                specification = deepcopy(originals[0]["data"])
                requested = package["execution_requirements"].get("exploratory_request")
                if requested:
                    specification["meaningful_effect"] = requested["meaningful_effect"]
                result["analysis_spec"] = specification
        elif kind == "review_result":
            result["result_review"] = _result_review(records, package)
        elif kind == "repair_implementation":
            old = _one(records, "implementation")
            findings = [f for r in records if r["kind"] in {"implementation_review", "result_review"}
                        for f in r["data"].get("findings", []) if f["artifact_id"] == old["artifact_id"]]
            if not findings:
                raise FrameworkError("scientific_gap", "Technical repair requires a concrete retained diagnostic or finding")
            specific = {"input_observation_key": ('dataset["samples"]', 'dataset["observations"]'),
                        "output_observation_key": ('json.dump({"records": rows}', 'json.dump({"observations": rows}'),
                        "finite_input_guard": ('if not values:', 'if not values or not all(math.isfinite(value) for value in values):')}
            if findings[0]["key"] in specific:
                implementation = deepcopy(old["data"])
                before, after = specific[findings[0]["key"]]
                for source in implementation["files"]:
                    source["text"] = source["text"].replace(before, after)
                result["implementation"] = implementation
            else:
                result["implementation"] = _implementation(records, package, repair=True)
            result["repair"] = {"original_implementation_id": old["artifact_id"],
                "finding_ids": [f["key"] for f in findings], "changed_locations": ["files.main.py"],
                "unchanged_scientific_definition": "The exact method, analysis, paired unit, data and estimator parameters are unchanged; only the implementation of their declared JSON contract is repaired."}
        return "StudyDraft", result
