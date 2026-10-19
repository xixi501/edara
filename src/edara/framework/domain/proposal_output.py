"""Task-scoped final-tool schemas over the unchanged ProposalDraft contract."""
from __future__ import annotations

from pydantic import ValidationError

from .contracts import FrameworkError
from .proposal import CandidateAssessment, ProposalDraft
from .screening_output import bind_screening_schema, validate_screenings


REQUIRED = {
    "candidate": ("candidate",),
    "check_candidate": ("assessment",),
    "compare_candidates": ("comparison",),
    "method": ("method",),
    "plan": ("plan",),
    "review_proposal": ("review",),
    "revise_candidate": ("candidate", "revision"),
    "revise_proposal": ("method", "plan", "revision"),
}
CONTENT_FIELDS = ("candidate", "assessment", "comparison", "method", "plan", "review", "revision")
REVIEW_KINDS = {"check_candidate", "compare_candidates", "review_proposal"}


def required_fields(kind):
    if kind not in REQUIRED:
        raise FrameworkError("scope_violation", "No proposal draft is authorized for this work kind")
    return REQUIRED[kind]


def output_rules(kind):
    return (f"Return ProposalDraft.kind={kind!r} with these non-null scientific objects: "
        + ", ".join(required_fields(kind))
        + ". Every other proposal content field must be omitted or null. Do not author another stage's objects, "
          "approve your own work, change the task kind, or hide a scientific change in a format correction.")


def _material_scope(kind, material_ids):
    if kind not in {"candidate", "revise_candidate"} or material_ids is None:
        return None
    if not material_ids["atom_ids"] or not material_ids["evidence_ids"]:
        raise FrameworkError("unbound_source", "Candidate output requires authorized usable technical atoms and source evidence")
    return material_ids


def draft_schema(kind, *, material_ids=None, scientific_coverage=False):
    required = required_fields(kind)
    schema = ProposalDraft.model_json_schema()
    if not scientific_coverage:
        for key in ("rubrics", "claims", "contribution"):
            schema["$defs"]["CandidateAssessment"]["properties"].pop(key, None)
        for key in ("exploration", "module_coverage"):
            schema["$defs"]["MaterialCoverageReview"]["properties"].pop(key, None)
        schema["$defs"]["RubricJudgment"]["properties"].pop("obligation_keys", None)
    bind_screening_schema(schema, reviewer=True)
    schema["description"] = output_rules(kind)
    if scientific_coverage and kind == "check_candidate":
        assessment = schema["$defs"]["CandidateAssessment"]
        for key in ("material_coverage", "rubrics", "claims", "contribution"):
            field = assessment["properties"][key]
            field.pop("default", None)
            field["anyOf"] = [value for value in field["anyOf"] if value.get("type") != "null"]
            assessment["required"].append(key)
        coverage = schema["$defs"]["MaterialCoverageReview"]
        for key in ("exploration", "module_coverage"):
            field = coverage["properties"][key]
            field.pop("default", None)
            field["anyOf"] = [value for value in field["anyOf"] if value.get("type") != "null"]
            coverage["required"].append(key)
        schema["description"] += (
            " The frozen scientific-coverage contract requires the complete stage-relative rubric, located claims, "
            "nearest-work contribution comparison, scoped actual exploration and source-module coverage. "
            "A gap or negative judgment is valid when it retains its concrete finding and supplementation need.")
    scope = _material_scope(kind, material_ids)
    if scope is not None:
        fields = schema["$defs"]["MaterialUseDraft"]["properties"]
        fields["atom_id"]["enum"] = list(scope["atom_ids"])
        fields["evidence_ids"].update(minItems=1, uniqueItems=True)
        fields["evidence_ids"]["items"]["enum"] = list(scope["evidence_ids"])
        schema["description"] += (" Material uses must select exact IDs from the supplied typed enums. "
            "A statement used as related work or a scope boundary is not a technical atom; do not relabel it or substitute another ID.")
    schema["properties"]["kind"] = {"type": "string", "const": kind}
    for name in CONTENT_FIELDS:
        if name in required:
            # The original field is exactly one domain object or null. Preserve
            # its complete domain schema while removing only the null option.
            variants = [variant for variant in schema["properties"][name]["anyOf"] if variant.get("type") != "null"]
            if len(variants) != 1:
                raise FrameworkError("proposal_schema_mismatch", "Proposal content is no longer one nullable domain object")
            schema["properties"][name] = variants[0]
            schema["required"].append(name)
        else:
            schema["properties"][name] = {"type": "null", "const": None, "default": None}
    definitions = schema.pop("$defs", {})

    def references(value):
        if isinstance(value, dict):
            own = {value["$ref"].removeprefix("#/$defs/")} if isinstance(value.get("$ref"), str) and value["$ref"].startswith("#/$defs/") else set()
            return own | set().union(*(references(item) for item in value.values()))
        if isinstance(value, list):
            return set().union(*(references(item) for item in value))
        return set()

    needed = references(schema)
    while True:
        expanded = needed | set().union(*(references(definitions[key]) for key in needed))
        if expanded == needed:
            break
        needed = expanded
    schema["$defs"] = {key: value for key, value in definitions.items() if key in needed}
    return schema


def validate_draft(value, task, *, material_ids=None, scientific_coverage=False):
    required = required_fields(task.work_kind)
    if isinstance(value, ProposalDraft):
        value = value.model_dump(mode="json")
    if (task.work_kind in REVIEW_KINDS) != (task.role == "reviewer"):
        raise FrameworkError("scope_violation", "Proposal task exceeds its authorized role")
    if isinstance(value, dict):
        supplied_kind = value.get("kind")
        if isinstance(supplied_kind, str) and supplied_kind in REQUIRED and supplied_kind != task.work_kind:
            raise FrameworkError("scope_violation", f"ProposalDraft.kind must remain the authorized role/work kind {task.work_kind!r}")
        if task.work_kind == "check_candidate" and value.get("assessment") is None:
            # Some native models return the complete assessment object
            # directly.  Accept only a fully valid CandidateAssessment, then
            # add the required envelope; no scientific field is changed.
            bare = {key: item for key, item in value.items() if key not in {"kind", "text"}}
            try:
                assessment_obj = CandidateAssessment.model_validate(bare)
            except ValidationError:
                pass
            else:
                value = {"kind": "check_candidate",
                         "text": value.get("text") or "Candidate assessment supplied in structured form.",
                         "assessment": assessment_obj.model_dump(mode="json")}
        forbidden = [name for name in CONTENT_FIELDS if name not in required and value.get(name) is not None]
        if forbidden:
            raise FrameworkError("scope_violation", f"ProposalDraft for {task.work_kind} must omit or set null: " + ", ".join(forbidden))
        missing = [name for name in required if value.get(name) is None]
        if missing:
            raise FrameworkError("invalid_model_output", f"ProposalDraft for {task.work_kind} requires non-null fields: " + ", ".join(missing))
        assessment = value.get("assessment")
        coverage = assessment.get("material_coverage") if isinstance(assessment, dict) else None
        if isinstance(coverage, dict):
            validate_screenings(coverage.get("sources", ()), "assessment.material_coverage.sources", reviewer=True)
    try:
        draft = ProposalDraft.model_validate(value)
    except ValidationError as error:
        detail = "; ".join(".".join(map(str, item["loc"])) + ": " + item["msg"] for item in
            error.errors(include_input=False, include_context=False, include_url=False))
        raise FrameworkError("invalid_model_output", f"ProposalDraft for {task.work_kind} failed validation: {detail}") from error
    if draft.kind != task.work_kind:
        raise FrameworkError("scope_violation", "Proposal draft exceeds its authorized role/work kind")
    if scientific_coverage and task.work_kind == "check_candidate":
        assessment = draft.assessment
        if any(getattr(assessment, key) is None for key in ("material_coverage", "rubrics", "claims", "contribution")):
            raise FrameworkError("invalid_model_output", "Scientific CandidateAssessment requires material_coverage, rubrics, claims and contribution")
        if assessment.material_coverage.exploration is None or assessment.material_coverage.module_coverage is None:
            raise FrameworkError("invalid_model_output", "Scientific material coverage requires exploration and module_coverage")
    scope = _material_scope(task.work_kind, material_ids)
    if scope is not None:
        for index, use in enumerate(draft.candidate.material_uses):
            if use.atom_id not in scope["atom_ids"]:
                raise FrameworkError("unbound_source", f"candidate.material_uses.{index}.atom_id must name an authorized usable technical atom")
            if (not use.evidence_ids or len(set(use.evidence_ids)) != len(use.evidence_ids)
                    or not set(use.evidence_ids) <= set(scope["evidence_ids"])):
                raise FrameworkError("unbound_source", f"candidate.material_uses.{index}.evidence_ids must name unique authorized usable statement or relation artifacts")
    return draft
