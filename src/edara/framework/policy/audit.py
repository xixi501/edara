"""Strict semantic Policy audits compiled against one frozen reference packet.

The model writes meanings and packet aliases. The program owns stored identity,
target and transition bindings. No unknown field or failed reference is dropped.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import digest
from ..research.models import TRANSITIONS
from .models import AuditDecision, PolicyDecision
from .offers import reference_catalog


LEGACY_COMPILER = "semantic-policy-audit/v1"
V2_COMPILER = "semantic-policy-audit/v2"
V3_COMPILER = "semantic-policy-audit/v3"
V4_COMPILER = "semantic-policy-audit/v4"
V5_COMPILER = "semantic-policy-audit/v5"
V6_COMPILER = "semantic-policy-audit/v6"
COMPILER = "semantic-policy-audit/v7"
COMPILERS = {LEGACY_COMPILER, V2_COMPILER, V3_COMPILER, V4_COMPILER, V5_COMPILER, V6_COMPILER, COMPILER}
PREREQUISITE_KINDS = {"eligible": "version", "current_version": "version",
                      "admitted_evidence": "evidence", "resolved_requirement": "requirement"}
DEADLINES = {"before_method": "idea_to_method", "before_proposal": "method_to_proposal",
             "before_plan_design": "proposal_to_plan_design", "before_execution": "plan_to_execution",
             "before_synthesis": "result_to_synthesis", "before_writing": "study_to_writing"}


class Prerequisite(Contract):
    condition: Literal["eligible", "current_version", "admitted_evidence", "resolved_requirement"]
    reference: str = Field(min_length=1)


class OutputCondition(Contract):
    text: str = Field(min_length=3, max_length=3000)
    target_ref: str = "action_output"
    deadline: Literal["this_stage", "action_completion", "before_method", "before_proposal",
                      "before_plan_design", "before_execution", "before_synthesis", "before_writing"] = "this_stage"


class ProgressAssessment(Contract):
    outcome_ref: str
    problem_ref: str
    judgment: Literal["confirmed", "rejected", "undetermined"]
    evidence_refs: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=3, max_length=2000)


class SemanticAudit(Contract):
    verdict: Literal["approve", "reject", "revise"]
    risk: Literal["low", "medium", "high"] = "medium"
    reason: str = Field(min_length=3, max_length=2000)
    required_changes: tuple[str, ...] = ()
    prerequisites: tuple[Prerequisite, ...] = ()
    output_requirements: tuple[OutputCondition, ...] = ()
    carried_limits: tuple[OutputCondition, ...] = ()
    progress_assessments: tuple[ProgressAssessment, ...] = ()


class ReportFulfillment(Contract):
    judgment: Literal["confirmed", "unresolved"]
    report_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=3, max_length=2000)


class ReportCondition(OutputCondition):
    fulfillment: ReportFulfillment | None = None


class ConclusionAudit(SemanticAudit):
    output_requirements: tuple[ReportCondition, ...] = ()
    prior_fulfillment: dict[str, ReportFulfillment] = Field(default_factory=dict)


def _value(decision):
    return decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)


def _outcomes(observation):
    result = {item["step_id"]: item for family in observation.get("families", []) for item in family.get("outcomes", [])}
    result.update({item["step_id"]: item for item in observation.get("outcomes", [])})
    return result


def _catalog(observation):
    catalog = reference_catalog(observation)
    requirements, reviews = {}, {}
    for version in observation.get("research", {}).get("artifacts", []):
        for requirement in version.get("requirements", []):
            requirements[requirement["requirement_id"]] = requirement
        bundle = version.get("eligibility", {}).get("review_bundle_id")
        if bundle:
            reviews[bundle] = version["version_id"]
    for index, (identity, item) in enumerate(sorted(requirements.items()), 1):
        catalog["h" + str(index)] = {"kind": "requirement", "id": identity, "label": item["text"]}
    for index, (identity, version) in enumerate(sorted(reviews.items()), 1):
        catalog["b" + str(index)] = {"kind": "review", "id": identity, "label": "Independent review of a supplied version"}
    for index, item in enumerate(observation.get("evidence_assessments", []), 1):
        identity = item.get("job_id") or item.get("action_job_id")
        if identity:
            catalog["a" + str(index)] = {"kind": "assessment", "id": identity, "label": "Recorded evidence assessment"}
    return catalog


def _reference_rules(value, observation, catalog, *, protocol):
    if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
        from .action_contract import audit_reference_rules
        return audit_reference_rules(value, observation, catalog, output_delivery=protocol in {COMPILER, V6_COMPILER}, review_output=protocol == COMPILER)
    versions = {item["version_id"]: item for item in observation.get("research", {}).get("artifacts", [])}
    target = versions.get(value.get("target_version")) or {}
    kind = value.get("artifact_kind") or target.get("kind")
    artifact = value["action"] in {"author_artifact", "review_version", "review_result", "synthesize_study"} and kind in TRANSITIONS
    prerequisites = {condition: [alias for alias, item in catalog.items() if item["kind"] == ref_kind]
                     for condition, ref_kind in PREREQUISITE_KINDS.items()}
    problems = [alias for alias, item in catalog.items()
                if item["kind"] == "problem" and item["id"] in value.get("problem_ids", ())]
    outputs, carried = {}, {}
    if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER} and value["action"] == "conclude":
        return {"prerequisite_refs": prerequisites,
                "output_targets": {"action_output": ["this_stage", "action_completion"]},
                "carried_targets": {"action_output": list(DEADLINES)}}
    problem_deadlines = ["this_stage", "action_completion", *DEADLINES]
    for alias in problems:
        outputs[alias] = problem_deadlines
        carried[alias] = list(DEADLINES)
    if artifact:
        ordered = list(TRANSITIONS.values())
        stage = ordered.index(TRANSITIONS[kind])
        due = [name for name, transition in DEADLINES.items() if ordered.index(transition) >= stage]
        later = [name for name, transition in DEADLINES.items() if ordered.index(transition) > stage]
        targets = ["action_output", *[alias for alias, item in catalog.items()
                                   if item["kind"] == "version" and item["id"] == value.get("target_version")]]
        outputs.update({alias: ["this_stage", *due] for alias in targets})
        carried.update({alias: later for alias in targets if later})
    elif problems:
        outputs["action_output"] = problem_deadlines
        carried["action_output"] = list(DEADLINES)
    return {"prerequisite_refs": prerequisites, "output_targets": outputs, "carried_targets": carried}


def _output_schema(rules, *, report=None, prior=None):
    """Use the same allowed bindings as the compiler, without choosing an opinion."""
    from copy import deepcopy
    schema = (ConclusionAudit if report is not None else SemanticAudit).model_json_schema()
    choices = [{"type": "object", "additionalProperties": False, "required": ["condition", "reference"],
                "properties": {"condition": {"const": condition}, "reference": {"enum": aliases}}}
               for condition, aliases in rules["prerequisite_refs"].items() if aliases]
    schema["properties"]["prerequisites"]["items"] = {"oneOf": choices} if choices else False
    for field, key in (("output_requirements", "output_targets"), ("carried_limits", "carried_targets")):
        choices = []
        for target, deadlines in rules[key].items():
            item = deepcopy(schema["$defs"]["ReportCondition" if report is not None and field == "output_requirements" else "OutputCondition"])
            item["required"] = ["text", "target_ref", "deadline"]
            item["properties"]["target_ref"] = {"const": target}
            item["properties"]["deadline"] = {"enum": deadlines}
            choices.append(item)
        schema["properties"][field]["items"] = {"oneOf": choices} if choices else False
    if report is not None:
        from .conclusions import report_locations
        schema["$defs"]["ReportFulfillment"]["properties"]["report_refs"]["items"] = {"enum": sorted(report_locations(report))}
        schema["properties"]["prior_fulfillment"] = {"type": "object", "additionalProperties": False,
            "properties": {alias: {"$ref": "#/$defs/ReportFulfillment"} for alias, item in (prior or {}).items()
                           if item.get("condition_kind") == "output"}}
    return schema


def _referenced_definitions(schema):
    """Remove misleading unused generic schemas, preserving every reachable rule."""
    from copy import deepcopy
    schema = deepcopy(schema)
    definitions = schema.get("$defs", {})
    used = set()
    def visit(value):
        if isinstance(value, dict):
            reference = value.get("$ref", "")
            if reference.startswith("#/$defs/"):
                name = reference[len("#/$defs/"):].split("/", 1)[0]
                if name not in used:
                    used.add(name)
                    visit(definitions[name])
            for key, child in value.items():
                if key != "$defs":
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)
    if used:
        schema["$defs"] = {name: value for name, value in definitions.items() if name in used}
    else:
        schema.pop("$defs", None)
    return schema


def build_audit_packet(decision, observation, *, protocol=COMPILER):
    if protocol not in COMPILERS:
        raise FrameworkError("audit_protocol_invalid", "Unsupported saved audit protocol")
    value, catalog = _value(decision), _catalog(observation)
    aliases = {item["id"]: name for name, item in catalog.items()}
    def project(item):
        if isinstance(item, str):
            return aliases.get(item, item)
        if isinstance(item, list):
            return [project(value) for value in item]
        if isinstance(item, dict):
            return {aliases.get(key, key): project(value) for key, value in item.items()
                    if key not in {"job_id", "execution_id", "owner_token", "policy_run_id", "step_id", "version_id",
                                   "artifact_id", "lineage_id", "content_hash", "topic_contract_version"}}
        return item
    versions = {item["version_id"]: item for item in observation.get("research", {}).get("artifacts", [])}
    evidence = {item["evidence_id"]: item for item in observation.get("evidence", [])}
    problems = {item["problem_id"]: item for item in observation.get("problems", [])}
    outcomes = _outcomes(observation)
    searches = {item["job_id"]: item for item in observation.get("run_requirements", {}).get("searches", [])}
    references = {}
    for alias, item in catalog.items():
        body = versions.get(item["id"]) or evidence.get(item["id"]) or problems.get(item["id"]) or outcomes.get(item["id"]) or searches.get(item["id"])
        references[alias] = {"kind": item["kind"], "label": item["label"], **({"material": project(body)} if body else {})}
    action = {key: value.get(key) for key in ("action", "artifact_kind", "reason", "proposed_change", "expected_information_or_resolution", "strategy")}
    action.update(target_ref=aliases.get(value.get("target_version")),
                  parent_refs=[aliases.get(identity) for identity in value.get("parent_versions", ())],
                  problem_refs=[aliases.get(identity) for identity in value.get("problem_ids", ())],
                  evidence_refs=[aliases.get(identity) for identity in value.get("evidence_refs", ())],
                  parameters=project(value.get("parameters", {})))
    contract = observation.get("research", {}).get("topic_contract") or {}
    scope = contract.get("payload", {})
    packet = {"protocol": protocol, "action": action, "references": references,
            "run_requirements": project({**{key: item for key, item in observation.get("run_requirements", {}).items() if key != "searches"},
                "search_refs": [aliases.get(item["job_id"]) for item in observation.get("run_requirements", {}).get("searches", [])]}),
            "research_goal": {"topic": scope.get("topic"), "user_constraints": scope.get("user_constraints", []),
                              "exclusion": scope.get("exclusion", []), "scoped_questions": [alias for alias, item in catalog.items() if item["kind"] == "rq"]},
            "output_schema": SemanticAudit.model_json_schema()}
    if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER}:
        params = value.get("parameters") or {}
        identity = value.get("target_version") or value.get("target") or params.get("hit_id") or params.get("document_sha256")
        action["target_ref"] = aliases.get(identity)
        sources = {item["hit_id"]: item for item in observation.get("literature_hits", [])}
        uploads = {item["document_sha256"]: item for item in observation.get("staged_documents", [])}
        if identity in sources or identity in uploads:
            material = dict(sources.get(identity) or uploads[identity])
            material.pop("path", None)
            references[aliases[identity]]["material"] = project(material)
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER} and identity not in aliases:
            paper = next((item for item in observation.get("source_states", []) if item["paper_id"] == identity), None)
            if paper:
                alias = "source_target"
                catalog[alias] = {"kind": "source", "id": identity, "label": paper.get("title", "Parsed source")}
                aliases[identity] = alias
                selected = set(params.get("section_ids", ()))
                material = {**paper, "sections": [item for item in paper.get("sections", [])
                                                   if not selected or item["section_id"] in selected]}
                material["omitted_section_count"] = len(paper.get("sections", [])) - len(material["sections"])
                references[alias] = {"kind": "source", "label": catalog[alias]["label"], "material": project(material)}
                action["target_ref"] = alias
                action["parameters"] = project(params)
        rules = _reference_rules(value, observation, catalog, protocol=protocol)
        from ..research.policy import is_light
        if is_light(value.get("review_policy_version")) and value["action"] == "conclude":
            rules["prerequisite_refs"]["eligible"] = []
            rules["prerequisite_refs"]["resolved_requirement"] = []
            packet["review_policy_version"] = value["review_policy_version"]
            packet["audit_scope"] = "Assess the early stopping rationale. An abandoned design need not be eligible; unresolved design suggestions may be disclosed. Do not require all scientific problems to be solved before admitting uncertainty."
        packet["reference_rules"] = rules
        packet["reference_kinds"] = {
            "source": "Search metadata; not admitted body evidence. Reading/admission may be this action's output.",
            "upload": "Staged document; existence is not parsing or scientific evidence admission.",
            "evidence": "Admitted body evidence with source references; not automatic scientific acceptance.",
            "problem": "A research question, defect or obligation; not a source or evidence."}
        report = None
        prior = {}
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER}:
            from .conclusions import proposed_report, stopping_context, prior_conditions
            packet["stopping_context"] = project(stopping_context(observation))
            if value["action"] == "conclude":
                report = proposed_report(value)
                prior = {aliases[item["problem_id"]]: item for item in prior_conditions(observation)}
                packet["proposed_report"] = project(report)
                packet["prior_report_conditions"] = project(prior)
                packet["report_verification"] = "Output conditions bind this exact report. Confirm fulfillment only with inspectable report_refs and a reason. " \
                    "Missing or unresolved fulfillment blocks publication. Future carried limits remain open, even after the report is published."
        packet["output_schema"] = _output_schema(rules, report=report, prior=prior)
    if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
        from .action_contract import ACTION_CONTRACT
        packet["action_contract_version"] = ACTION_CONTRACT
        from ..topic.models import project_constraints
        target_kind = value.get("artifact_kind") or versions.get(value.get("target_version"), {}).get("kind")
        if value["action"] in {"seek_evidence", "admit_evidence"}:
            target_kind = "source_selection"
        elif value["action"] == "conclude" and not target_kind:
            target_kind = (observation.get("mandate") or {}).get("target_stage", "proposal")
        packet["research_goal"].update(project_constraints(scope, target_kind))
    if protocol in {COMPILER, V6_COMPILER}:
        from .action_contract import deadline_semantics
        packet["deadline_semantics"] = deadline_semantics(value, observation, catalog, packet["reference_rules"], review_output=protocol == COMPILER)
        packet["output_schema"] = _referenced_definitions(packet["output_schema"])
    return packet


def compile_audit(raw, decision, observation, *, protocol=COMPILER):
    packet = build_audit_packet(decision, observation, protocol=protocol)
    wire = (ConclusionAudit if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER} and _value(decision)["action"] == "conclude" else SemanticAudit).model_validate(raw)
    value, catalog = _value(decision), _catalog(observation)
    versions = {item["version_id"]: item for item in observation.get("research", {}).get("artifacts", [])}
    target = versions.get(value.get("target_version"))
    kind = value.get("artifact_kind") or (target or {}).get("kind")
    artifact_action = value["action"] in {"author_artifact", "review_version", "review_result", "synthesize_study"} and kind in TRANSITIONS
    def ref(alias, kinds, path="audit.reference"):
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
            from .action_contract import resolve_reference
            return resolve_reference(alias, catalog, tuple(sorted(kinds)), field_path=path, code="audit_reference_invalid")
        item = catalog.get(alias)
        if not item or item["kind"] not in kinds:
            raise FrameworkError("audit_reference_invalid", "Audit must use a matching reference from its frozen packet: " + alias)
        return item["id"]
    prerequisites = []
    for index, item in enumerate(wire.prerequisites):
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
            from .action_contract import PREREQUISITE_KINDS
            ref(item.reference, {PREREQUISITE_KINDS[item.condition]}, "prerequisites." + str(index) + ".reference")
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER} and item.reference not in packet["reference_rules"]["prerequisite_refs"][item.condition]:
            raise FrameworkError("audit_reference_invalid", "Audit condition requires its declared reference type: " + item.reference)
        kinds = {"eligible": {"version"}, "current_version": {"version"}, "admitted_evidence": {"evidence"}, "resolved_requirement": {"requirement"}}[item.condition]
        prerequisites.append({"condition": item.condition, "reference": ref(item.reference, kinds)})
    def condition(item, carried, index=0):
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER}:
            targets = packet["reference_rules"]["carried_targets" if carried else "output_targets"]
            if item.target_ref not in targets:
                if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
                    from .action_contract import fail
                    fail("audit_target_invalid", "Audit output target is outside this action's typed bindings",
                         field_path=("carried_limits" if carried else "output_requirements") + "." + str(index) + ".target_ref",
                         expected={"aliases": list(targets)}, actual=item.target_ref,
                         actual_ref_kind=catalog.get(item.target_ref, {}).get("kind"), correctable=True,
                         allowed_changes=("reference_representation_preserving_bound_identity",))
                raise FrameworkError("audit_target_invalid", "Audit output target is outside this action's typed bindings: " + item.target_ref)
            if item.deadline not in targets[item.target_ref]:
                if protocol in {COMPILER, V6_COMPILER, V5_COMPILER}:
                    from .action_contract import fail
                    fail("audit_deadline_invalid", "Audit condition has no legal deadline for this target",
                         field_path=("carried_limits" if carried else "output_requirements") + "." + str(index) + ".deadline",
                         expected=targets[item.target_ref], actual=item.deadline, correctable=True,
                         allowed_changes=("declared_deadline_with_semantic_equivalence_proof",))
                raise FrameworkError("audit_deadline_invalid", "Audit condition has no legal deadline for this target")
        if protocol in {COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER} and value["action"] == "conclude":
            from .conclusions import proposed_report, report_locations
            report = proposed_report(value)
            verification = getattr(item, "fulfillment", None)
            proof = verification.model_dump(mode="json") if verification else None
            if proof:
                locations = report_locations(report)
                if (proof["judgment"] == "confirmed" and not proof["report_refs"] or
                        any(ref not in locations for ref in proof["report_refs"])):
                    raise FrameworkError("audit_report_verification_invalid", "Fulfillment needs actual nonempty fields of this exact report")
                proof["bindings"] = {ref: digest(locations[ref]) for ref in proof["report_refs"]}
            return {"text": item.text, "target_type": "conclusion", "target_ref": item.target_ref,
                    "deadline": item.deadline, "report_hash": digest(report), "verification": proof}
        if (protocol == COMPILER and value["action"] in {"review_version", "review_result"}
                and item.target_ref == "action_output" and not carried):
            return {"text": item.text, "target_type": "review_output", "target_version": value["target_version"],
                    "artifact_kind": kind, "required_by": TRANSITIONS[kind], "deadline": "action_completion"}
        if artifact_action and item.target_ref == "action_output":
            version = target
        elif artifact_action and item.target_ref in catalog and catalog[item.target_ref]["kind"] == "version":
            identity = ref(item.target_ref, {"version"})
            if identity != value.get("target_version"):
                raise FrameworkError("audit_target_invalid", "Audit cannot impose a condition on another artifact")
            version = versions[identity]
        else:
            version = None
            if item.target_ref == "action_output":
                problems = list(value.get("problem_ids") or [])
                if not problems:
                    raise FrameworkError("audit_problem_required", "A nonartifact output condition needs an explicit supplied problem alias")
            else:
                problems = [ref(item.target_ref, {"problem"})]
                if value.get("problem_ids") and not set(problems) <= set(value["problem_ids"]):
                    raise FrameworkError("audit_target_invalid", "Condition is outside this action's problems")
            return {"text": item.text, "target_type": "problem", "problem_ids": problems,
                    "deadline": "action_completion" if item.deadline == "this_stage" else item.deadline}
        transition = TRANSITIONS[kind]
        delivery = None
        if protocol in {COMPILER, V6_COMPILER}:
            from .action_contract import artifact_delivery_binding
            delivery = artifact_delivery_binding(value, target_ref=item.target_ref, deadline=item.deadline, carried=carried)
        required_by = delivery["required_by"] if delivery else transition if item.deadline == "this_stage" else DEADLINES.get(item.deadline)
        ordered = list(TRANSITIONS.values())
        if required_by not in ordered or ordered.index(required_by) < ordered.index(transition) or carried and ordered.index(required_by) <= ordered.index(transition):
            raise FrameworkError("audit_deadline_invalid", "Artifact condition needs a legal current/future milestone; carried limits must be future")
        return {"text": item.text, "required_by": required_by, "target_type": "artifact", "artifact_kind": kind,
                "artifact_id": (version or {}).get("artifact_id"), "target_version": (version or {}).get("version_id"),
                **({"delivery_deadline": delivery["delivery_deadline"]} if delivery else {})}
    progress = []
    outcomes = _outcomes(observation)
    for index, item in enumerate(wire.progress_assessments):
        path = "progress_assessments." + str(index)
        outcome, problem = ref(item.outcome_ref, {"outcome"}, path + ".outcome_ref"), ref(item.problem_ref, {"problem"}, path + ".problem_ref")
        if problem not in outcomes[outcome].get("problem_ids", []):
            raise FrameworkError("audit_progress_unbound", "Progress assessment must concern that exact outcome's problem")
        progress.append({"outcome_step_id": outcome, "problem_id": problem, "judgment": item.judgment,
                         "evidence_refs": [ref(alias, {"evidence", "version", "review", "assessment"}, path + ".evidence_refs." + str(i)) for i, alias in enumerate(item.evidence_refs)], "reason": item.reason})
    outputs = [condition(item, False, i) for i, item in enumerate(wire.output_requirements)]
    carried = [condition(item, True, i) for i, item in enumerate(wire.carried_limits)]
    if isinstance(wire, ConclusionAudit):
        from .conclusions import prior_conditions
        prior = {alias: item for item in prior_conditions(observation)
                 for alias, ref_value in catalog.items() if ref_value["id"] == item["problem_id"]}
        allowed = {alias for alias, item in prior.items() if item.get("condition_kind") == "output"}
        if set(wire.prior_fulfillment) - allowed:
            raise FrameworkError("audit_report_verification_invalid", "Prior fulfillment must reference a supplied report obligation")
        for alias, item in prior.items():
            future = item["condition_kind"] == "carried"
            original = ReportCondition(text=item["text"], target_ref="action_output", deadline=item["deadline"],
                                       fulfillment=None if future else wire.prior_fulfillment.get(alias))
            bound = {**condition(original, future), "source_requirement": item["problem_id"]}
            (carried if future else outputs).append(bound)
    return AuditDecision(verdict=wire.verdict, risk=wire.risk, reason=wire.reason, required_changes=wire.required_changes,
                         prerequisites=tuple(prerequisites), output_requirements=tuple(outputs),
                         carried_limits=tuple(carried), progress_assessments=tuple(progress),
                         compilation={"version": protocol, "raw_sha256": digest(raw), "packet_sha256": digest(packet)})


def compile_processed_audit(receipt, decision, observation, *, protocol=COMPILER):
    """Compile only the scientific payload, retaining its original output proof."""
    result = compile_audit(receipt["result"], decision, observation, protocol=protocol)
    if not (receipt.get("output_contract") or receipt.get("contract")):
        return result
    return result.model_copy(update={"compilation": {
        **result.compilation, "raw_sha256": digest(receipt["raw_result"]),
        "output_processing": {"processing_id": receipt.get("processing_id"),
                              "metadata": receipt.get("metadata", {}),
                              "payload_sha256": digest(receipt["result"])},
    }})


def recover_empty_audit(raw, decision, observation, *, protocol):
    """Explicitly recover unknown top-level nulls without relaxing strict audits.

    The original raw remains the receipt identity. All declared and nested fields
    pass unchanged through the original protocol's complete semantic compiler.
    """
    from copy import deepcopy

    if not isinstance(raw, dict) or not all(isinstance(key, str) for key in raw):
        raise FrameworkError("audit_empty_recovery_invalid", "Audit recovery requires one JSON object")
    removed = sorted(key for key in raw if key not in SemanticAudit.model_fields)
    if not removed or any(raw[key] is not None for key in removed):
        raise FrameworkError("audit_empty_recovery_invalid", "Only unknown top-level null fields are recoverable")
    normalized = deepcopy(raw)
    for key in removed:
        del normalized[key]
    result = compile_audit(normalized, decision, observation, protocol=protocol)
    original_hash = digest(raw)
    return result.model_copy(update={"compilation": {
        **result.compilation, "raw_sha256": original_hash,
        "representation_recovery": {
            "version": "audit-empty-null/v1",
            "original_raw_sha256": original_hash,
            "normalized_raw_sha256": digest(normalized),
            "removed_fields": removed,
        },
    }})


def record_problem_conditions(conn, audit, *, step_id, job_id):
    """Persist semantic conditions in the existing problem store, not artifact Gates."""
    from .requirements import verified_source
    from .science import PolicyScienceService
    from ..execution.store import row, transaction
    value = _value(audit)
    with transaction(conn):
        _, actual, decision, _ = verified_source(conn, step_id=step_id, job_id=job_id)
        from .review_output_recovery import effective_audit
        actual = effective_audit(conn, step_id, actual)
        if actual != AuditDecision.model_validate(value).model_dump(mode="json"):
            raise FrameworkError("audit_requirement_source_invalid", "Problem conditions differ from the actual audit")
        science, result = PolicyScienceService(conn), []
        for group, item in [(group, item) for group in ("output_requirements", "carried_limits") for item in actual[group]]:
            if item.get("target_type") == "conclusion":
                if group == "output_requirements" and (item.get("verification") or {}).get("judgment") == "confirmed":
                    continue
                kind = "output" if group == "output_requirements" else "carried"
                result.append(science.register_problem("topic", {
                    "criterion": "audit_report_condition:" + digest([decision.get("mandate_version"), kind, item["text"], item["deadline"]]),
                    "stage": "conclusion", "required_action": "verify_report" if kind == "output" else "carry_limit",
                    "text": item["text"], "deadline": item["deadline"], "target_type": "conclusion", "condition_kind": kind,
                    "mandate_version": decision.get("mandate_version"), "report_hash": item["report_hash"],
                    "source_ref": "policy-step:" + step_id}))
                continue
            if item.get("target_type") != "problem":
                continue
            for parent in item["problem_ids"]:
                source = row(conn, "SELECT family_id FROM policy_science_problems WHERE problem_id=?", (parent,))
                if not source:
                    raise FrameworkError("audit_problem_missing", "Referenced problem is not persisted")
                result.append(science.register_problem(source["family_id"], {
                    "criterion": "audit_condition:" + digest([parent, item["text"], item["deadline"]]),
                    "stage": "research", "required_action": "resolve", "text": item["text"],
                    "parent_problem_id": parent, "deadline": item["deadline"], "source_ref": "policy-step:" + step_id}))
        return result
