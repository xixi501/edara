"""One final ScienceDraft contract for the task's authorized work kind."""
from __future__ import annotations

from pydantic import ValidationError

from .contracts import FrameworkError
from .science import ScienceDraft
from .screening_output import bind_screening_schema, validate_screenings


KINDS = {"acquire", "extract", "review", "synthesize", "resolve_gap"}
RULES = {
    "acquire": "Record acquisition and reading outcomes, source references, failures and remaining gaps. "
        "Do not create atoms, statements, relations or review judgments. Those require a separately authorized extraction or review task.",
    "extract": "Produce source-bound atoms, statements and relations. Do not approve them or resolve the research gap.",
    "review": "Produce independent item-level review judgments for the assigned objects. Do not author new scientific objects or resolve gaps. "
        "For every artifact in package.review_artifact_ids, its ReviewItem.span_ids must include the full required_source_span_ids "
        "shown on that artifact's review view, and may cite only spans actually delivered in mandatory_spans or read_span results. "
        "For a relation this required set is the union of the atom and statement source citations. Author execution dependencies "
        "and the draft's top-level span_ids are not substitutes for each item's declared coverage. This coverage rule applies to "
        "accepted, rejected and insufficient verdicts alike; it does not determine the scientific verdict or resolve an objection.",
    "synthesize": "Produce the problem anchor using only package.eligible_evidence_ids as adopted artifact_ids. "
        "package.artifact_ids is a readable context grant and includes insufficient/rejected evidence for objections. "
        "Keep those objections and gaps explicit, without adopting their unqualified scientific claims. "
        "Do not create extraction objects or review judgments, and do not close a gap.",
    "resolve_gap": "Assess the original gap using only package.eligible_evidence_ids as adopted artifact_ids. "
        "Readable insufficient/rejected objects remain objections, not adopted evidence. A resolution is a proposal for independent review, "
        "not an approval or automatic closure. Do not create extraction objects or review judgments.",
}


def forbidden_fields(kind, *, material_coverage=False):
    if kind not in KINDS:
        raise FrameworkError("scope_violation", "No scientific draft is authorized for this work kind")
    fields = []
    if kind != "extract":
        fields.extend(("atoms", "statements", "relations"))
    if not material_coverage or kind not in {"acquire", "extract"}:
        fields.append("source_screenings")
    if kind != "review":
        fields.append("reviews")
    if kind != "acquire":
        fields.append("gap_results")
    return tuple(fields)


def draft_schema(kind, *, material_coverage=False, eligible_evidence_ids=None, acquisition_gap_ids=None, review_artifact_ids=None, scientific_coverage=False):
    """Express Python's separate_duties validator in the actual tool schema.

    Empty defaults remain legal, so old fake model dictionaries need no content
    rewrite. The fields cannot carry another role's scientific work.
    """
    schema = ScienceDraft.model_json_schema()
    if not scientific_coverage or kind != "extract":
        schema["properties"].pop("extraction_coverage", None)
    bind_screening_schema(schema)
    schema["description"] = RULES.get(kind, "")
    schema["properties"]["kind"] = {"type": "string", "const": kind}
    if scientific_coverage and kind == "extract":
        schema["required"].append("extraction_coverage")
        field = schema["properties"]["extraction_coverage"]
        field.pop("default", None)
        field["anyOf"] = [value for value in field["anyOf"] if value.get("type") != "null"]
        field["anyOf"][0]["minItems"] = 1
        schema["description"] += (
            " Declare concrete relevant mechanism and experiment modules, extracted objects or justified exclusions, "
            "pending reads and parsing limitations with exact source spans. No fixed modules or atoms per paper are required. "
            "This author receipt is not an independent sufficiency judgment.")
    if kind == "review":
        schema["required"].append("reviews")
        schema["properties"]["reviews"]["description"] = (
            "Required structured judgments for every assigned review_artifact_id; narrative text alone is not a submission.")
        if review_artifact_ids is not None:
            schema["$defs"]["ReviewItem"]["properties"]["artifact_id"] = {"type": "string", "enum": list(review_artifact_ids)}
    if kind == "acquire" and acquisition_gap_ids is not None:
        schema["required"].append("gap_results")
        schema["properties"]["gap_results"].update(minItems=len(acquisition_gap_ids), maxItems=len(acquisition_gap_ids))
        schema["$defs"]["GapAcquisitionResult"]["properties"]["gap_id"] = {"type": "string", "enum": list(acquisition_gap_ids)}
    if kind in {"synthesize", "resolve_gap"} and eligible_evidence_ids is not None:
        schema["properties"]["artifact_ids"]["items"] = {"type": "string", "enum": list(eligible_evidence_ids)}
    for name in forbidden_fields(kind, material_coverage=material_coverage):
        schema["properties"][name] = {"type": "array", "const": [], "maxItems": 0, "default": []}
    if kind != "resolve_gap":
        schema["properties"]["gap_resolved"] = {"type": "boolean", "const": False, "default": False}
    # Omit definitions of scientific objects unavailable to this task. They
    # would otherwise still invite extraction content in an acquisition prompt.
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
    if needed:
        schema["$defs"] = {key: value for key, value in definitions.items() if key in needed}
    return schema


def validate_draft(value, task, *, material_coverage=False, eligible_evidence_ids=None, scientific_coverage=False):
    if isinstance(value, ScienceDraft):
        value = value.model_dump(mode="json")
    excluded = forbidden_fields(task.work_kind, material_coverage=material_coverage)
    if isinstance(value, dict):
        supplied_kind = value.get("kind")
        if isinstance(supplied_kind, str) and supplied_kind in KINDS and supplied_kind != task.work_kind:
            raise FrameworkError("scope_violation", f"ScienceDraft.kind must remain the authorized role/work kind {task.work_kind!r}")
        illegal = [name for name in excluded if value.get(name)]
        if task.work_kind != "resolve_gap" and value.get("gap_resolved"):
            illegal.append("gap_resolved")
        if illegal:
            raise FrameworkError("scope_violation", f"ScienceDraft for {task.work_kind} cannot supply nonempty/true fields: "
                + ", ".join(illegal) + ". " + RULES[task.work_kind])
        validate_screenings(value.get("source_screenings", ()), "source_screenings")
    try:
        draft = ScienceDraft.model_validate(value)
    except ValidationError as error:
        detail = "; ".join(".".join(map(str, item["loc"])) + ": " + item["msg"] for item in
            error.errors(include_input=False, include_context=False, include_url=False))
        raise FrameworkError("invalid_model_output", f"ScienceDraft for {task.work_kind} failed validation: {detail}") from error
    if draft.kind != task.work_kind or (draft.kind == "review") != (task.role == "reviewer"):
        raise FrameworkError("scope_violation", "Scientific draft exceeds its authorized role and work kind")
    if scientific_coverage and task.work_kind == "extract" and not draft.extraction_coverage:
        raise FrameworkError("invalid_model_output", "Scientific extraction requires explicit source-module coverage")
    if draft.kind in {"synthesize", "resolve_gap"} and eligible_evidence_ids is not None and not set(draft.artifact_ids) <= set(eligible_evidence_ids):
        raise FrameworkError("unreviewed_evidence", "Adopted artifact_ids must belong to the frozen eligible_evidence_ids; other readable objects remain objections or gaps")
    return draft
