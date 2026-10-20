"""Deterministic proposal reasoning over delivered content and tool results only.

This model exercises engineering contracts; its explicit synthetic language is
not an implementation of real scientific understanding or scientific quality.
"""
from __future__ import annotations

from copy import deepcopy

from ..domain.contracts import FrameworkError
from ..domain.workspace import DecisionDraft
from .science_fake import ScienceFakeModel, visible, _outputs, _readings

CRITERIA = tuple(f"{dimension}-{number:02d}" for dimension in
                 ("prb", "bas", "att", "dat", "ana", "res", "val") for number in (1, 2))


def _records(context, tools):
    result = {record["artifact_id"]: record for record in context.get("artifacts", [])}
    for record in _outputs(tools, "read_artifact"):
        if isinstance(record, dict) and record.get("artifact_id"):
            result[record["artifact_id"]] = record
    return list(result.values())


def _one(records, kind):
    matching = [record for record in records if record["kind"] == kind and record.get("current", True)]
    if not matching:
        raise FrameworkError("invalid_prompt", f"Proposal task lacks a current {kind}")
    return matching[-1]


def _candidate(records, identity=None):
    return (next(record for record in records if record["artifact_id"] == identity)
            if identity else _one(records, "candidate"))


def _revision_candidate(records, package):
    candidates = [r for r in records if r["kind"] == "candidate"
                  and (not package.get("subject_id") or r.get("subject_id") == package["subject_id"])]
    affected = {f["artifact_id"] for f in package.get("dependency_findings", [])}
    if affected:
        candidates = [r for r in candidates if r["artifact_id"] in affected]
    if not candidates:
        raise FrameworkError("invalid_prompt", "Revision lacks its exact authorized candidate subject")
    return max(candidates, key=lambda r: r.get("version", 1))


def _finding(artifact_id, key, locations, reason, required_change, criterion_id=None):
    return {"key": key, "artifact_id": artifact_id, "locations": locations,
            "reason": reason, "required_change": required_change,
            "criterion_id": criterion_id, "blocking": True}


def _obligation(key, affected, condition):
    return {"key": key, "affected_ids": affected, "condition": condition,
            "observation": "Measure condition C before intervention and report score differences within eligible observations.",
            "support_rule": "Condition C is established and the prespecified score contrast is positive.",
            "refutation_rule": "Condition C is violated or the eligible score contrast is nonpositive.",
            "uncertainty_rule": "Condition measurement or the score contrast is inconclusive.",
            "data_or_control": "Held-out observations, measured condition C and an unchanged control.",
            "failure_impact": "The applicability claim remains unestablished or is refuted in this setting.",
            "stop_or_revise": "Stop this branch on violated applicability; preserve inconclusive findings for a bounded revision."}


def _make_candidate(package, records):
    atoms = [record for record in records if record["kind"] == "atom" and record.get("current", True)
             and record.get("review_status") == "accepted"]
    evidence = [record["artifact_id"] for record in records if record["kind"] in {"statement", "relation"}
                and record.get("review_status") == "accepted" and record.get("current", True)]
    if not atoms or not evidence:
        raise FrameworkError("insufficient_evidence", "Candidate creation needs independently reviewed atoms and evidence")
    brief = package["design_brief"].lower()
    scope = list(package["problem"]["scope"])
    restrict = "restricting eligibility" in brief or "restrict eligibility" in brief
    if restrict:
        scope = ["Only observations satisfying condition C are eligible; report excluded observations separately."]
    mechanism_phrase = "independent-sample analysis" if "use method n" in brief else "adaptive selection"
    atom = next((item for item in atoms if mechanism_phrase in item["data"]["mechanism"].lower()), atoms[0])
    related = [r for r in records if r["kind"] == "relation" and r.get("review_status") == "accepted"
               and r["data"].get("atom_id") == atom["artifact_id"]]
    if related:
        evidence = list(dict.fromkeys(identity for r in related for identity in (r["artifact_id"], r["data"]["statement_id"])))
    mechanism = atom["data"]["mechanism"]
    adaptation = ("Measure condition C before intervention, exclude observations failing C, and restrict every claim to the eligible subset."
                  if restrict else "Preserve the source mechanism in the stated target context.")
    context = list(scope)
    uses = [{"key": "selection", "atom_id": atom["artifact_id"], "evidence_ids": evidence,
             "target_context": context, "adaptation": adaptation,
             "claim": "The reported mechanism may improve the measured score within this explicit target scope."}]
    if "cross-sample shared information" in brief:
        uses[0].update(key="shared_information",
                      target_context=[*scope, "Share information across samples before selection."],
                      adaptation="Pool cross-sample information for adaptive selection.")
        independent_atom = next((item for item in atoms if "Analysis requires independent samples." in item["data"]["conditions"]), None)
        if independent_atom is None:
            raise FrameworkError("insufficient_evidence", "Composition requires a source-bound independent-sample analysis atom")
        uses.append({"key": "independent_analysis", "atom_id": independent_atom["artifact_id"],
                     "evidence_ids": evidence, "target_context": [*scope, "Analysis requires independent samples."],
                     "adaptation": "Analyze scores as independent sample observations.",
                     "claim": "An independent-sample contrast attributes the score difference to selection."})
        mechanism += " Pool cross-sample information, then analyze samples as independent."
    elif "keep information within" in brief:
        uses[0]["adaptation"] = "Apply selection separately to each independent sample without cross-sample sharing."
        mechanism += " Preserve each sample's independent information boundary."
    elif "measurement schedule" in brief:
        uses[0]["adaptation"] = "Measure condition C before selection and adapt only the measurement schedule."
        mechanism += " Observe condition C before intervention."
    return {"title": "Eligibility-bounded adaptive selection" if restrict else f"{mechanism_phrase.capitalize()} in the stated target context",
            "mechanism": mechanism, "target_context": context,
            "predictions": ["The prespecified score contrast against the unchanged control is positive within the eligible population."],
            "falsifiers": ["Condition C fails, or the prespecified eligible score contrast is nonpositive."],
            "alternative_explanations": ["Measurement selection or unequal information may explain the observed score contrast."],
            "scope": scope, "material_uses": uses}


def _assess(candidate, records=(), package=None):
    data = candidate["data"]
    problem_scope = " ".join((package or {}).get("problem", {}).get("scope", [])).lower()
    unobservable = any(phrase in problem_scope for phrase in
                      ("unobservable", "not observable", "cannot be observed", "cannot be measured", "cannot measure"))
    bound = {use["key"]: use for use in candidate.get("bound_materials", [])}
    if set(bound) != {use["key"] for use in data["material_uses"]}:
        raise FrameworkError("invalid_prompt", "Candidate assessment requires every program-bound original condition")
    conditions, interactions, obligations, findings = [], [], [], []
    for index, use in enumerate(data["material_uses"]):
        actual = " ".join((*use["target_context"], *data["scope"])).lower()
        source = " ".join(bound[use["key"]]["original_conditions"])
        judgment = "contradicted" if "violates condition c" in actual else "unknown" if "condition c is unknown" in actual else "supported"
        if "condition c" in source.lower():
            adaptation = use["adaptation"].lower()
            measurable_filter = (not unobservable and "measure condition c" in adaptation
                                 and "before intervention" in adaptation and "exclude" in adaptation
                                 and "eligible" in adaptation and "satisfying condition c" in " ".join(data["scope"]).lower())
            if not measurable_filter:
                if "violates condition c" in problem_scope:
                    judgment = "contradicted"
                elif "condition c is unknown" in problem_scope or unobservable:
                    judgment = "unknown"
        elif "independent samples" in source.lower():
            judgment = ("contradicted" if "samples are dependent" in actual + problem_scope else
                        "unknown" if "independence is unknown" in actual + problem_scope else "supported")
        counter = [r for r in records if r["kind"] == "relation" and r.get("review_status") == "accepted"
                   and r.get("current", True) and r["data"].get("atom_id") == use["atom_id"]
                   and r["data"].get("relation") == "contradicts"]
        if counter:
            judgment = "contradicted"
        keys = []
        if judgment == "unknown":
            key = f"verify_{use['key']}"
            keys.append(key)
            obligations.append(_obligation(key, [use["key"]], source))
            if unobservable:
                findings.append(_finding(candidate["artifact_id"], f"unobservable_{use['key']}",
                    [f"material_uses.{index}.adaptation", "scope"],
                    "The actual research problem makes condition C unobservable; the proposed measurement cannot establish eligibility.",
                    "Provide an observable discriminating condition or replace this inapplicable mechanism; a promise to measure the inaccessible condition is insufficient.", "val-01"))
        conditions.append({"material_key": use["key"], "judgment": judgment,
                           "reason": f"Compare bound source condition ({source}) with the explicit target context and scope.",
                           "evidence_ids": list(dict.fromkeys([*use["evidence_ids"], *[r["artifact_id"] for r in counter]])),
                           "critical": True, "obligation_keys": keys})
        if judgment == "contradicted":
            findings.append(_finding(candidate["artifact_id"], f"condition_{use['key']}",
                ["scope", f"material_uses.{index}.target_context", f"material_uses.{index}.adaptation"],
                "Current independently reviewed evidence contradicts this use." if counter else "The target population violates the source's applicability condition C.",
                "Address the specific counterevidence or revise the actual mechanism and claim." if counter else "Restrict eligibility and the claim to an observable C-satisfying subset, or replace the incompatible mechanism.", "dat-01"))
    for source in data["material_uses"]:
        for target in data["material_uses"]:
            if source["key"] == target["key"]:
                continue
            sharing = "cross-sample" in source["adaptation"].lower() and "pool" in source["adaptation"].lower()
            independent = "independent" in " ".join(bound[target["key"]]["original_conditions"]).lower()
            conflict = sharing and independent
            interactions.append({"from_key": source["key"], "to_key": target["key"],
                "judgment": "contradicted" if conflict else "no_interaction",
                "affected_conditions": ["Analysis requires independent samples."] if conflict else [],
                "reason": ("Pooling information across samples changes the independent-sample premise of the downstream analysis."
                           if conflict else "This directed use does not change the receiving component's recorded input or applicability premise."),
                "evidence_ids": list(dict.fromkeys(source["evidence_ids"] + target["evidence_ids"])),
                "critical": True, "obligation_keys": []})
            if conflict:
                findings.append(_finding(candidate["artifact_id"], f"interaction_{source['key']}_{target['key']}",
                    ["mechanism", "material_uses.0.adaptation", "material_uses.1.target_context"],
                    "Information sharing destroys the declared independence required by the second component.",
                    "Remove cross-sample sharing or replace the independence-based analysis with a justified dependent-sample design.", "att-01"))
    resolved, resolution_evidence = [], []
    prior = {f["key"]: f for r in records if r["kind"].removesuffix("_challenge") in {"assessment", "comparison", "proposal_review", "revision"}
             for f in r["data"].get("findings", [])}
    if package and "review_findings" in package:
        prior = {f["key"]: f for f in package["review_findings"] if f["blocking"]}
    for key, finding in prior.items():
        if key.startswith("dependency-"):
            refs = {identity for use in data["material_uses"] for identity in (use["atom_id"], *use["evidence_ids"])}
            live = {r["artifact_id"] for r in records if r.get("current", True) and r.get("review_status") == "accepted"}
            old = next((r for r in records if r["artifact_id"] == finding["artifact_id"]), None)
            old_refs = {identity for use in old["data"]["material_uses"] for identity in (use["atom_id"], *use["evidence_ids"])} if old else refs
            if refs <= live and refs != old_refs:
                resolved.append(key)
                resolution_evidence.extend(sorted(refs))
                continue
        if key == "independent_replication_missing":
            reports = [r for r in records if r["kind"] == "statement" and r.get("review_status") == "accepted"
                       and "independent replication of condition c finds" in r["data"].get("statement", "").lower()]
            if reports:
                # Having the requested report resolves its absence. A negative
                # report still produces the separate contradiction above.
                resolved.append(key)
                resolution_evidence.extend(r["artifact_id"] for r in reports)
                continue
        old = next((r for r in records if r["kind"] == "candidate" and r["artifact_id"] == finding["artifact_id"]), None)
        if old is None:
            continue
        changed = old["data"]["scope"] != data["scope"] and any(
            before["adaptation"] != after["adaptation"] and "exclude" in after["adaptation"].lower()
            for before, after in zip(old["data"]["material_uses"], data["material_uses"]))
        if changed and not any(f["key"] == key for f in findings):
            resolved.append(key)
            resolution_evidence.extend((old["artifact_id"], candidate["artifact_id"]))
        elif not any(f["key"] == key for f in findings):
            findings.append({**finding, "artifact_id": candidate["artifact_id"],
                             "reason": "The original conflict has no independently established substantive resolution: " + finding["reason"]})
    for finding in findings:
        for condition in conditions:
            if finding["key"] == "condition_" + condition["material_key"]:
                finding["judgment_keys"] = ["condition:" + condition["material_key"]]
        for interaction in interactions:
            if finding["key"] == "interaction_" + interaction["from_key"] + "_" + interaction["to_key"]:
                finding["judgment_keys"] = ["interaction:" + interaction["from_key"] + "->" + interaction["to_key"]]
    return {"candidate_id": candidate["artifact_id"], "conditions": conditions, "interactions": interactions,
            "obligations": obligations, "findings": findings,
            "resolved_finding_keys": resolved, "resolution_evidence": list(dict.fromkeys(resolution_evidence)),
            "reason": "Checked every source-bound use and every ordered composition, preserving unknown conditions."}


def _compare(records, package):
    candidates = [record for record in records if record["kind"] == "candidate" and record.get("current", True)]
    assessments = {record["data"]["candidate_id"]: record for record in records
                   if record["kind"] == "assessment" and record.get("current", True)}
    if len(candidates) != 2 or any(c["artifact_id"] not in assessments for c in candidates):
        raise FrameworkError("invalid_prompt", "Joint comparison requires two exact candidates and their assessments")
    from ..storage.review_pairs import proposed_pass
    challenges = [r for r in records if r["kind"] == "assessment_challenge"]
    selectable = [c for c in candidates if all(proposed_pass(r) for r in challenges if r["data"]["candidate_id"] == c["artifact_id"])
                  and not any(f["blocking"] for f in assessments[c["artifact_id"]]["data"]["findings"])
                  and not any(item["judgment"] == "contradicted" and item.get("critical", True)
                              for item in (*assessments[c["artifact_id"]]["data"]["conditions"],
                                           *assessments[c["artifact_id"]]["data"]["interactions"]))]
    preferred = next((c for c in selectable if not assessments[c["artifact_id"]]["data"]["obligations"]),
                     selectable[0] if selectable else candidates[0])
    if "prefer the predicted efficiency of adaptive selection" in " ".join(package["problem"]["success_conditions"]).lower():
        preferred = next((c for c in selectable if "adaptive selection" in c["data"]["mechanism"].lower()), preferred)
    return {"candidate_ids": [c["artifact_id"] for c in candidates],
            "assessment_ids": [assessments[c["artifact_id"]]["artifact_id"] for c in candidates],
            "recommendation": "select" if selectable else "revise", "preferred_candidate_id": preferred["artifact_id"],
            "reasons": ["Compare the same question and current evidence, exclude critical applicability or composition conflicts, and retain explicit validation obligations.",
                        "The recommended candidate has no critical unresolved conflict." if selectable else "Neither candidate is presently selectable; a targeted scientific revision is required."],
            "findings": [] if selectable else [f for r in [assessments[preferred["artifact_id"]], *challenges]
                if r["data"]["candidate_id"] == preferred["artifact_id"] for f in r["data"]["findings"]]}


def _method(candidate, package, repaired=False):
    conditions = list(dict.fromkeys(condition for use in candidate["bound_materials"] for condition in use["original_conditions"]))
    pilot = "fits preprocessing on all observations" in " ".join(package["problem"]["success_conditions"]).lower()
    boundary = ("Fit preprocessing on all observations before partitioning train and test."
                if pilot and not repaired else "Fit preprocessing on training observations only; test outcomes remain inaccessible until evaluation.")
    return {"candidate_id": candidate["artifact_id"], "inputs": ["Observations, measured condition C and a fixed train/test partition."],
            "outputs": ["Per-observation adaptive-selection score and eligibility indicator."],
            "definition": " ".join((candidate["data"]["mechanism"], boundary,
                                      *(use["adaptation"] for use in candidate["data"]["material_uses"]))),
            "intervention": "Enable the selected mechanism within the declared eligible population.",
            "control_difference": "Disable the selected mechanism while holding observations, split and measurement fixed.",
            "information_boundary": boundary, "conditions": conditions,
            "preparation": ["Record the input partition and eligibility before evaluating outcomes."]}


def _plan(method, records, package=None):
    obligations = next((record["data"]["obligations"] for record in records
                        if record["kind"] == "assessment" and record["data"]["candidate_id"] == method["data"]["candidate_id"]), [])
    if package and "review_obligations" in package:
        obligations = package["review_obligations"]
    return {"candidate_id": method["data"]["candidate_id"], "method_id": method["artifact_id"],
            "groups": ["Adaptive selection", "Unchanged control on the identical eligible observations"],
            "data_uses": [method["data"]["information_boundary"], "Use held-out outcomes only for the prespecified contrast."],
            "analysis_unit": "An eligible observation with its recorded grouping and information boundary.",
            "metrics": ["Paired score difference and applicability coverage"], "repetitions": "Five fixed independent input seeds.",
            "aggregation": "Report each seed, the paired mean difference and uncertainty without selecting favorable runs.",
            "parameters": ["Keep selection and control parameters fixed before viewing held-out outcomes."],
            "budget": "Bound the future experiment to five paired comparisons; actual execution is not authorized in this stage.",
            "stopping_rules": ["Stop on an applicability violation or exceeded future experiment budget."],
            "interpretation_rules": ["Positive eligible contrast supports only the stated scope; nonpositive refutes the predicted gain; inconclusive remains unknown."],
            "obligations": obligations, "experiment_status": "not_run"}


def _review(records, package):
    method, plan = _one(records, "method"), _one(records, "plan")
    candidate = _candidate(records, method["data"]["candidate_id"])
    definition = method["data"]["definition"]
    mechanism_change = (candidate["data"]["mechanism"] not in definition
                        or any(use["adaptation"] not in definition for use in candidate["data"]["material_uses"]))
    leakage = "all observations before partitioning" in method["data"]["information_boundary"].lower()
    findings = ([_finding(method["artifact_id"], "test_information_leak", ["definition", "information_boundary"],
                 "Preprocessing sees test observations before partitioning, so the advertised held-out comparison is not independent.",
                 "Fit preprocessing on training observations only and propagate that boundary to Plan.data_uses.", "dat-02")]
                if leakage else [])
    if leakage:
        findings.extend((
            _finding(method["artifact_id"], "comparison_information_leak", ["information_boundary"],
                "The comparison advertises held-out evaluation while its preprocessing has already used test observations.",
                "Fit preprocessing on training observations only so the declared comparison information boundary can be checked.", "bas-02"),
            _finding(plan["artifact_id"], "verification_information_leak", ["data_uses"],
                "The Plan inherits preprocessing on all observations, so its held-out data cannot provide the promised independent verification.",
                "Propagate training-only preprocessing to the Plan's data uses and reserve held-out observations for verification.", "val-01"),
        ))
    if mechanism_change:
        findings.append(_finding(candidate["artifact_id"], "candidate_mechanism_changed", ["mechanism", "material_uses"],
            "The expanded method no longer preserves the selected mechanism or material adaptation.",
            "Return to the candidate layer, explicitly revise the mechanism and recheck its conditions using the inherited candidate quota.", "att-02"))
    if method["data"]["information_boundary"] not in plan["data"]["data_uses"]:
        findings.append(_finding(plan["artifact_id"], "plan_information_boundary", ["data_uses"],
            "The validation plan does not preserve the method's actual information boundary.",
            "Propagate the exact method information boundary to the measurement and analysis data uses.", "bas-02"))
    expected = next((r["data"]["obligations"] for r in records if r["kind"] == "assessment"
                     and r["data"]["candidate_id"] == candidate["artifact_id"]), [])
    if any(obligation not in plan["data"]["obligations"] for obligation in expected):
        findings.append(_finding(plan["artifact_id"], "missing_unknown_validation", ["obligations"],
            "An unresolved scientific condition lacks its complete promised verification in this plan.",
            "Restore the observation, support/refutation/uncertainty rules, control, failure impact and stop/revision rule.", "val-02"))
    if not plan["data"]["stopping_rules"] or not plan["data"]["interpretation_rules"]:
        findings.append(_finding(plan["artifact_id"], "missing_feedback_rules", ["stopping_rules", "interpretation_rules"],
            "The plan cannot distinguish when to stop, revise or preserve uncertainty.",
            "Define result-dependent stopping and interpretation rules before execution.", "val-02"))
    requires_replication = ("independent replication of condition c" in " ".join(package["problem"]["success_conditions"]).lower()
                           and any("condition c" in condition.lower() for material in candidate["bound_materials"]
                                   for condition in material["original_conditions"]))
    replication = any(r["kind"] == "statement" and r.get("review_status") == "accepted"
                      and "independent replication of condition c finds" in r["data"].get("statement", "").lower()
                      for r in records)
    if requires_replication and not replication:
        finding = _finding(candidate["artifact_id"], "independent_replication_missing", ["material_uses", "scope"],
            "The complete proposal depends on condition C, but no independent replication report has been read and reviewed.",
            "Retrieve the independent replication of method M under condition C, read its complete conditions and findings, and independently review its evidence before reevaluating this candidate.", "val-01")
        finding["required_action"] = "supplement"
        findings.append(finding)
    prior_findings = [f for record in records if record["kind"] in {"proposal_review", "proposal_review_challenge"} for f in record["data"]["findings"]]
    if "review_findings" in package:
        prior_findings = [f for f in package["review_findings"] if f["blocking"]]
    reasons = {
        "prb-01": "The selected candidate restricts its claim to " + "; ".join(candidate["data"]["scope"]),
        "prb-02": "The prediction would resolve whether adaptive selection helps the explicitly eligible population; the outcome is not asserted.",
        "bas-01": "The unchanged control isolates selection under the declared intervention: " + method["data"]["control_difference"],
        "bas-02": "Method and Plan share the comparison groups and information boundary: " + method["data"]["information_boundary"],
        "att-01": "All adopted source conditions are retained; composition remains subject to the independent candidate assessment.",
        "att-02": "The defined intervention and control address the predicted score contrast, with alternative measurement and information explanations preserved.",
        "dat-01": "Source applicability is retained in Method.conditions; any unknown is a validation obligation rather than a proven result.",
        "dat-02": "The actual prepared information boundary is " + method["data"]["information_boundary"],
        "ana-01": "The plan states an analysis unit, repeated paired comparison and aggregation: " + plan["data"]["aggregation"],
        "ana-02": "Conclusions remain limited by " + "; ".join(plan["data"]["interpretation_rules"]),
        "res-01": "The future resource choice is bounded by " + plan["data"]["budget"],
        "res-02": "Inputs, outputs, parameters, data uses and stopping rules define a bounded future execution; it has not run.",
        "val-01": "The held-out contrast and unchanged control provide an independent future verification path with all experiments not_run.",
        "val-02": "Unknown conditions retain full verification obligations and result-dependent stop or revision rules: " + "; ".join(plan["data"]["stopping_rules"]),
    }
    failed = {f["criterion_id"] for f in findings}
    resolved = sorted({f["key"] for f in prior_findings} - {f["key"] for f in findings})
    return {"candidate_id": method["data"]["candidate_id"], "method_id": method["artifact_id"], "plan_id": plan["artifact_id"],
            "rubrics": [{"criterion_id": criterion, "applicability": "applicable",
                         "rating": "major_gap" if criterion in failed else "stage_adequate",
                         "reason": reasons[criterion] + (" A recorded finding blocks this obligation." if criterion in failed else ""),
                         "artifact_ids": [method["data"]["candidate_id"], method["artifact_id"], plan["artifact_id"]]}
                        for criterion in CRITERIA],
            "findings": findings, "resolved_finding_keys": resolved,
            "resolution_evidence": [method["artifact_id"], plan["artifact_id"]] if resolved else []}


class ProposalFakeModel(ScienceFakeModel):
    @property
    def _llm_type(self):
        return "edara-framework-proposal-fake-v4"

    @staticmethod
    def _decision(payload):
        legal, observation = payload["legal_actions"], payload["observation"]
        proposals = [item["proposal"] for item in observation.get("research", []) if item.get("proposal")]
        if not proposals:
            return ScienceFakeModel._decision(payload)
        science_ready = [action for action in legal if action.get("action") == "dispatch"
                         and action.get("work_kind") in {"review", "extract"} and not action.get("assignments")]
        if science_ready:
            choice = ScienceFakeModel._decision({**payload, "legal_actions": science_ready})
            if choice["action"] == "dispatch":
                return choice
        # Kernel supplies admissible immutable subjects. The model selects their
        # scientific purpose from visible completed assessments and comparisons.
        for kind in ("check_candidate", "candidate", "compare_candidates"):
            for action in legal:
                if action.get("action") == "dispatch" and any(a["work_kind"] == kind for a in action.get("assignments", [])):
                    return {**{k: v for k, v in action.items() if k in DecisionDraft.model_fields},
                            "reason": f"Current exact artifacts warrant {kind}; independent branches can continue in flight."}
        comparisons = [record for proposal in proposals for record in proposal.get("artifacts", [])
                       if record["kind"] == "comparison" and record.get("current", True)]
        for comparison in reversed(comparisons):
            data = comparison["data"]
            if data["recommendation"] == "select":
                action = next((a for a in legal if a.get("action") == "select"
                               and a.get("comparison_id") == comparison["artifact_id"]
                               and a.get("selected_candidate_id") == data["preferred_candidate_id"]), None)
                if action:
                    return {**action, "reason": "Select the exact jointly compared candidate with no critical unresolved conflict, retaining all unknown validation obligations."}
        supplement = any(record.get("current", True) and (
            record["kind"] in {"comparison", "comparison_challenge"} and record["data"].get("recommendation") == "supplement"
            or record["kind"] in {"proposal_review", "proposal_review_challenge"} and any(f.get("required_action") == "supplement"
                                                        for f in record["data"].get("findings", [])))
            for proposal in proposals for record in proposal.get("artifacts", []))
        if supplement:
            action = next((a for a in legal if a.get("action") == "dispatch" and a.get("work_kind") == "acquire"), None)
            if action:
                return {**action, "reason": "The independent scientific review identifies a concrete missing report; acquire only the authorized evidence addressing that original finding."}
        for kind in ("revise_candidate", "revise_proposal", "method", "plan", "review_proposal"):
            for action in legal:
                if action.get("action") == "dispatch" and any(a["work_kind"] == kind for a in action.get("assignments", [])):
                    return {**{k: v for k, v in action.items() if k in DecisionDraft.model_fields},
                            "reason": f"The visible selection, findings and inherited revision quota warrant {kind}."}
        science_legal = [a for a in legal if not a.get("assignments") and a.get("action") != "select"]
        science_choice = ScienceFakeModel._decision({**payload, "legal_actions": science_legal})
        if science_choice["action"] != "stop":
            return science_choice
        return {"action": "stop", "reason": "No further authorized scientific change is available; preserve the current proposal review, unknown conditions and unresolved issues."}

    @staticmethod
    def _science_worker(messages):
        prompt, context, tools = visible(messages)
        package, kind = context.get("package", {}), prompt.get("work_kind")
        records = _records(context, tools)
        if not package.get("problem"):
            return ScienceFakeModel._science_worker(messages)
        # Explicit immutable artifact and source rereads form a real local tool
        # loop. A later step depends on the returned content, not a call counter.
        if not _outputs(tools, "read_artifact") and records:
            primary = next((r for r in records if r["kind"] == "candidate"), records[0])
            return "read_artifact", {"artifact_id": primary["artifact_id"]}
        readings = _readings(context, tools)
        if not _outputs(tools, "read_span") and readings:
            return "read_span", {"span_id": next(iter(readings))}
        result = {"kind": kind, "text": "Reasoned from the supplied exact artifacts, original source conditions and current stage obligations."}
        if kind == "candidate":
            result["candidate"] = _make_candidate(package, records)
        elif kind == "check_candidate":
            result["assessment"] = _assess(_one(records, "candidate"), records, package)
        elif kind == "compare_candidates":
            result["comparison"] = _compare(records, package)
        elif kind == "method":
            result["method"] = _method(_one(records, "candidate"), package)
        elif kind == "plan":
            result["plan"] = _plan(_one(records, "method"), records, package)
        elif kind == "review_proposal":
            result["review"] = _review(records, package)
        elif kind == "revise_candidate":
            old = _revision_candidate(records, package)
            new = deepcopy(old["data"])
            references = []
            if not old.get("current", True) or package.get("dependency_findings"):
                for index, use in enumerate(new["material_uses"]):
                    original_atom = next((r for r in records if r["artifact_id"] == use["atom_id"]), None)
                    mechanism = original_atom["data"]["mechanism"] if original_atom else old["data"]["mechanism"]
                    current = next((r for r in records if r["kind"] == "atom" and r.get("current", True)
                                    and r.get("review_status") == "accepted" and r["data"]["mechanism"] == mechanism), None)
                    if current is None:
                        raise FrameworkError("insufficient_evidence", "Stale use lacks a current independently reviewed replacement atom")
                    relations = [r for r in records if r["kind"] == "relation" and r.get("current", True)
                                 and r.get("review_status") == "accepted" and r["data"].get("atom_id") == current["artifact_id"]]
                    statements = {r["artifact_id"] for r in records if r["kind"] == "statement"
                                  and r.get("current", True) and r.get("review_status") == "accepted"}
                    relations = [r for r in relations if r["data"]["statement_id"] in statements]
                    if not relations:
                        raise FrameworkError("insufficient_evidence", "Stale use lacks a current reviewed evidence relationship")
                    evidence_ids = list(dict.fromkeys(identity for r in relations for identity in (r["artifact_id"], r["data"]["statement_id"])))
                    use.update(atom_id=current["artifact_id"], evidence_ids=evidence_ids)
                    references.extend((use["atom_id"], *evidence_ids))
            new["scope"] = ["Only observations satisfying condition C are eligible; report excluded observations separately."]
            new["target_context"] = list(new["scope"])
            for use in new["material_uses"]:
                use["target_context"] = list(new["scope"])
                use["adaptation"] = "Measure condition C before intervention, exclude failures, and restrict the claimed effect to the eligible subset."
                use["claim"] = "The mechanism may improve scores only in the measured C-satisfying eligible subset."
            findings = [f for record in records if record["kind"].removesuffix("_challenge") in {"assessment", "comparison", "proposal_review", "revision"} for f in record["data"].get("findings", [])
                        if f["artifact_id"] == old["artifact_id"]]
            findings.extend(package.get("dependency_findings", []))
            if "review_findings" in package:
                findings = [f for f in package["review_findings"] if f["blocking"] and f["artifact_id"] == old["artifact_id"]]
                findings.extend(package.get("dependency_findings", []))
            changed = [field for field in ("scope", "target_context") if old["data"][field] != new[field]]
            changed.extend(f"material_uses.{index}.{field}" for index, use in enumerate(new["material_uses"])
                           for field in ("atom_id", "evidence_ids", "target_context", "adaptation", "claim")
                           if old["data"]["material_uses"][index][field] != use[field])
            result.update(candidate=new, revision={"original_ids": [old["artifact_id"]],
                "finding_keys": list(dict.fromkeys(f["key"] for f in findings)),
                "changed_locations": changed,
                "new_evidence_ids": list(dict.fromkeys(references)), "expected_resolution": "Rebind stale references to current reviewed evidence and explicitly measure eligibility before intervention; independent reassessment must check both the new source conditions and the actual target scope."})
        elif kind == "revise_proposal":
            candidate, old_method, old_plan = _one(records, "candidate"), _one(records, "method"), _one(records, "plan")
            method = _method(candidate, package, repaired=True)
            plan = _plan({**old_method, "data": method}, records, package)
            findings = [f for record in records if record["kind"] in {"proposal_review", "proposal_review_challenge"} for f in record["data"]["findings"]]
            if "review_findings" in package:
                findings = [f for f in package["review_findings"] if f["blocking"]]
            result.update(method=method, plan=plan, revision={"original_ids": [old_method["artifact_id"], old_plan["artifact_id"]],
                "finding_keys": list(dict.fromkeys(f["key"] for f in findings)),
                "changed_locations": ["method.definition", "method.information_boundary", "plan.data_uses"],
                "new_evidence_ids": [], "expected_resolution": "Exclude test information from preprocessing and propagate the repaired information boundary to the linked analysis plan; rereview remains required."})
        else:
            raise FrameworkError("invalid_prompt", f"Unknown proposal work kind: {kind}")
        return "ProposalDraft", result
