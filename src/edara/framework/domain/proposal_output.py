"""Task-scoped final-tool schemas over the unchanged ProposalDraft contract."""
from __future__ import annotations

from pydantic import ValidationError

from .contracts import FrameworkError
from .proposal import ProposalDraft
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


def draft_schema(kind):
    required = required_fields(kind)
    schema = ProposalDraft.model_json_schema()
    bind_screening_schema(schema, reviewer=True)
    schema["description"] = output_rules(kind)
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


def validate_draft(value, task):
    required = required_fields(task.work_kind)
    if isinstance(value, ProposalDraft):
        value = value.model_dump(mode="json")
    if (task.work_kind in REVIEW_KINDS) != (task.role == "reviewer"):
        raise FrameworkError("scope_violation", "Proposal task exceeds its authorized role")
    if isinstance(value, dict):
        supplied_kind = value.get("kind")
        if isinstance(supplied_kind, str) and supplied_kind in REQUIRED and supplied_kind != task.work_kind:
            raise FrameworkError("scope_violation", f"ProposalDraft.kind must remain the authorized role/work kind {task.work_kind!r}")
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
    return draft
