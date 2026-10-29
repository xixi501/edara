"""Structured diagnostics for declared references inside a scientific draft.

Only validators, not model output, declare which relation may be corrected.
These facts do not validate a scientific claim or select a replacement value.
"""
from __future__ import annotations

from pydantic_core import PydanticCustomError


REFERENCE_ERROR = "draft_reference_invalid"
FIELD_ERROR = "draft_field_invalid"


def reference_error(rule_id, field_path, actual, allowed_values, *, message):
    return PydanticCustomError(REFERENCE_ERROR, message, {
        "rule_id": rule_id, "reference_path": list(field_path), "actual": actual,
        "allowed_values": list(allowed_values), "allowed_changes": [list(field_path)]})


def field_error(rule_id, field_path, actual, expected, *, message):
    """A validator-declared field constraint, not a guessed replacement value."""
    return PydanticCustomError(FIELD_ERROR, message, {
        "rule_id": rule_id, "reference_path": list(field_path), "actual": actual,
        "expected": dict(expected), "allowed_changes": [list(field_path)]})


def validation_diagnostics(error):
    """Preserve all typed failures; unknown business rules remain non-correctable."""
    failures = []
    errors = error.errors(include_url=False, include_input=False)
    for item in errors:
        context = item.get("ctx") or {}
        declared = (isinstance(context.get("rule_id"), str) and isinstance(context.get("reference_path"), list)
                    and ((item["type"] == REFERENCE_ERROR and isinstance(context.get("allowed_values"), list))
                         or (item["type"] == FIELD_ERROR and isinstance(context.get("expected"), dict))))
        prefix = list(item["loc"])
        failure = {"code": item["type"], "field_path": prefix, "message": item["msg"],
                   "correctable": declared, "allowed_changes": []}
        if declared:
            failure.update(rule_id=context["rule_id"], field_path=prefix + context["reference_path"],
                           actual=context.get("actual"), expected=({"allowed_values": context["allowed_values"]}
                               if item["type"] == REFERENCE_ERROR else context["expected"]),
                           allowed_changes=[prefix + path for path in context["allowed_changes"]])
        failures.append(failure)
    # Pydantic may discard invalid tuple items and then emit a second minimum-
    # length error. Preserve that diagnostic, but do not misclassify a container
    # emptied solely by explicitly correctable item failures as a program error.
    for item, failure in zip(errors, failures):
        context = item.get("ctx") or {}
        path = failure["field_path"]
        children = [f for f in failures if len(f["field_path"]) > len(path)
                    and f["field_path"][:len(path)] == path]
        indices = {f["field_path"][len(path)] for f in children
                   if type(f["field_path"][len(path)]) is int}
        if (item["type"] == "too_short" and context.get("actual_length") == 0
                and str(context.get("field_type", "")).lower() in {"tuple", "list"}
                and type(context.get("min_length")) is int and len(indices) >= context["min_length"]
                and children and all(f["correctable"] for f in children)):
            allowed = [p for f in children for p in f["allowed_changes"]]
            failure.update(correctable=True, rule_id="declared_item_failure_cascade",
                           expected={"minItems": context["min_length"]}, derived_from=[f["field_path"] for f in children],
                           allowed_changes=[p for i, p in enumerate(allowed) if p not in allowed[:i]])
    return {"classification": "draft_validation", "correctable": bool(failures) and all(f["correctable"] for f in failures),
            "failures": failures, "next_action": "correct_original_draft" if failures and all(f["correctable"] for f in failures)
            else "inspect_consumer_contract"}
