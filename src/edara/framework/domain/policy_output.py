"""Per-observation Policy output contract, derived only from Kernel offers.

The persistent DecisionDraft remains unchanged. Its Pydantic model validators
are not represented by model_json_schema(), so that generic schema is not a
sufficient instruction or validation contract for a live Policy.
"""
from __future__ import annotations

import json
from copy import deepcopy

from pydantic import ValidationError

from .contracts import FrameworkError
from .workspace import POLICY_ACTIONS, DecisionDraft, Observation, decision_conflicts


def _array(values, *, minimum=1):
    return {"type": "array", "items": {"enum": deepcopy(values)},
            "minItems": minimum, "uniqueItems": True}


def _object(action, fields, optional=()):
    properties = {"action": {"const": action}, **fields,
                  "reason": {"type": "string", "minLength": 1}}
    return {"type": "object", "properties": properties,
            "required": [key for key in properties if key not in optional],
            "additionalProperties": False}


def _unique(values):
    return list({json.dumps(value, sort_keys=True): value for value in values}.values())


def _errors(schema, value, path="$"):
    """Validate the small schema vocabulary emitted below; never coerce IDs.

    The boolean marks an authorization mismatch, which cannot justify a paid
    format correction. Shape errors retain their precise JSON field path.
    """
    if "const" in schema and value != schema["const"]:
        return [(True, f"{path}: must equal {schema['const']!r}")]
    if "enum" in schema and value not in schema["enum"]:
        return [(True, f"{path}: must match one of the supplied authorized values exactly")]
    kind = schema.get("type")
    expected = {"object": dict, "array": list, "string": str}.get(kind)
    if expected and not isinstance(value, expected):
        return [(False, f"{path}: expected {kind}")]
    if kind == "object":
        fields = schema["properties"]
        errors = [(False, f"{path}.{key}: required") for key in schema["required"] if key not in value]
        errors.extend((False, f"{path}.{key}: not allowed in this action shape")
                      for key in value if key not in fields)
        for key in sorted(value.keys() & fields.keys()):
            errors.extend(_errors(fields[key], value[key], path + "." + key))
        return errors
    if kind == "array":
        errors = []
        if len(value) < schema["minItems"]:
            errors.append((False, f"{path}: requires at least {schema['minItems']} item(s)"))
        if len(_unique(value)) != len(value):
            errors.append((False, f"{path}: duplicate selections are not allowed"))
        for index, item in enumerate(value):
            errors.extend(_errors(schema["items"], item, f"{path}[{index}]"))
        return errors
    if kind == "string" and len(value) < schema["minLength"]:
        return [(False, f"{path}: must not be empty")]
    return []


def _items(value):
    return list(value) if isinstance(value, (list, tuple)) else []


def _action_key(value):
    action = value.get("action") if isinstance(value, dict) else None
    if isinstance(action, str) and action.casefold() in POLICY_ACTIONS:
        return action.casefold()
    return None


def _path(parts) -> str:
    return "$." + ".".join("*" if isinstance(part, int) else str(part) for part in parts)


def _container(parts) -> str:
    normalized = ["*" if isinstance(part, int) else str(part) for part in parts]
    return "$" + ("." + ".".join(normalized) if normalized else "")


def _pydantic_defects(value):
    extras, defects, value_errors = {}, set(), []
    try:
        DecisionDraft.model_validate(value)
    except ValidationError as error:
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            loc, kind = tuple(item["loc"]), item["type"]
            if kind == "extra_forbidden":
                container = _container(loc[:-1])
                extras[container] = extras.get(container, 0) + 1
            elif kind == "missing":
                defects.add(("missing", _path(loc)))
            elif kind == "value_error":
                value_errors.append(item["msg"])
            else:
                defects.add(("invalid", _path(loc)))
    return extras, defects, value_errors


def _candidates(contract, value):
    if not isinstance(value, dict):
        return []
    found = [variant for variant in contract.variants
             if variant["properties"]["action"]["const"] == value.get("action")]
    if value.get("action") == "dispatch":
        matching = [variant for variant in found
                    if ("assignments" in variant["properties"]) == bool(value.get("assignments"))]
        if matching:
            found = matching
    return found


def _present_mismatch(schema, value) -> bool:
    if not isinstance(value, dict) or schema.get("type") != "object":
        return False
    properties = schema.get("properties", {})
    for key, item in value.items():
        sub = properties.get(key)
        if sub is None:
            continue
        if "const" in sub and item != sub["const"]:
            return True
        if "enum" in sub and item not in sub["enum"]:
            return True
        if sub.get("type") == "object" and _present_mismatch(sub, item):
            return True
    return False


def _contract_defects(variant, value):
    extras, defects = {}, set()
    for scope, message in _errors(variant, value):
        if scope:
            continue
        path, _, tail = message.partition(": ")
        if tail == "not allowed in this action shape":
            parts = path.split(".")[1:]
            container = _container(parts[:-1])
            extras[container] = extras.get(container, 0) + 1
        elif tail == "required":
            defects.add(("missing", path))
        elif tail == "duplicate selections are not allowed":
            defects.add(("duplicate", path))
        else:
            defects.add(("invalid", path))
    return extras, defects


class PolicyOutputContract:
    """Offer nonempty subsets without allowing the model to rewrite scopes."""

    def __init__(self, actions: list[dict], observation: Observation):
        variants, scoped, target_groups, cancel_ids = [], [], {}, []
        for action in actions:
            kind = action["action"]
            if kind == "dispatch":
                if action.get("assignments"):
                    scoped.extend(action["assignments"])
                elif action.get("acquisition_scope"):
                    grant = action["acquisition_scope"]
                    acquisition = {"type": "object", "properties": {
                        "gap_ids": _array(grant["gap_ids"]),
                        "method": {"enum": grant["methods"]},
                        "target_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 0, "uniqueItems": True},
                        "expected_change": {"type": "string", "minLength": 1}},
                        "required": ["gap_ids", "method", "expected_change"], "additionalProperties": False}
                    variants.append(_object("dispatch", {"role": {"const": action["role"]},
                        "work_kind": {"const": "acquire"}, "targets": _array(action["targets"]), "acquisition": acquisition}))
                else:
                    key = (action["role"], action.get("work_kind"))
                    target_groups.setdefault(key, []).extend(action["targets"])
            elif kind == "select":
                variants.append(_object(kind, {key: {"const": action[key]}
                    for key in ("comparison_id", "selected_candidate_id")}))
            elif kind == "cancel":
                cancel_ids.extend(action.get("cancel_task_ids", action.get("task_ids", ())))
            elif kind == "wait":
                variants.append(_object(kind, {}))
            elif kind == "close_gaps":
                variants.append(_object(kind, {"resolve_gap_ids": _array(action["resolve_gap_ids"])}))
            elif kind == "stop":
                # Existing source-review admission checks this same evidence
                # again transactionally. Arrival alone is never gap resolution.
                gaps = _unique([gap for view in observation.research
                    for resolution in view.get("accepted_resolutions", ())
                    for gap in resolution["gap_ids"]])
                fields = {"resolve_gap_ids": _array(gaps, minimum=0)} if gaps else {}
                variants.append(_object(kind, fields, optional=("resolve_gap_ids",)))
            else:
                raise FrameworkError("unsupported_policy_action", "Kernel offered an unknown Policy action")
        if scoped:
            variants.append(_object("dispatch", {"assignments": _array(_unique(scoped))}))
        for (role, work_kind), targets in target_groups.items():
            fields = {"role": {"const": role}, "targets": _array(_unique(targets))}
            if work_kind is not None:
                fields["work_kind"] = {"const": work_kind}
            variants.append(_object("dispatch", fields))
        if cancel_ids:
            variants.append(_object("cancel", {"cancel_task_ids": _array(_unique(cancel_ids))}))
        self.variants = _unique(variants)
        self.schema = {"title": "CurrentPolicyDecision", "type": "object", "oneOf": self.variants}

    def structural_defects(self, value) -> dict:
        """One Policy-only structural diagnosis; admission itself is unchanged."""
        if not isinstance(value, dict):
            return {"action": None, "extra": {}, "defects": [["invalid", "$"]]}
        extras, defects, value_errors = _pydantic_defects(value)
        conflicts = decision_conflicts(value)
        defects |= {(conflict.kind, conflict.key) for conflict in conflicts}
        if value_errors and not conflicts:
            defects.add(("conflict", value_errors[0]))
        candidates = _candidates(self, value)
        preferred = [variant for variant in candidates if not _present_mismatch(variant, value)]
        for variant in (preferred or candidates):
            variant_extras, variant_defects = _contract_defects(variant, value)
            for container, count in variant_extras.items():
                extras[container] = max(extras.get(container, 0), count)
            defects |= variant_defects
        return {"action": _action_key(value),
                "extra": dict(sorted(extras.items())),
                "defects": sorted([list(defect) for defect in defects])}

    def validate(self, value) -> DecisionDraft:
        try:
            draft = DecisionDraft.model_validate(value)
        except ValidationError as error:
            details = "; ".join(".".join(map(str, item["loc"])) + ": " + item["msg"]
                for item in error.errors(include_input=False, include_context=False, include_url=False))
            candidates = [variant for variant in self.variants if isinstance(value, dict)
                          and variant["properties"]["action"]["const"] == value.get("action")]
            if candidates:
                errors = min((_errors(variant, value) for variant in candidates), key=len)
                details += "; " + "; ".join(message for _, message in errors)
            raise FrameworkError("invalid_model_output", "Policy DecisionDraft validation failed: " + details) from error
        candidates = [variant for variant in self.variants
                      if variant["properties"]["action"]["const"] == draft.action]
        if not candidates:
            raise FrameworkError("illegal_action", "Policy action is absent from the current authorized offers")
        # Prefer the matching dispatch shape for useful diagnostics. This does
        # not choose an action or turn one representation into another.
        if draft.action == "dispatch":
            matching = [v for v in candidates if ("assignments" in v["properties"]) == bool(draft.assignments)]
            if matching:
                candidates = matching
        failures = [_errors(variant, value) for variant in candidates]
        if any(not failure for failure in failures):
            return draft
        errors = min(failures, key=len)
        code = "illegal_action" if any(scope for scope, _ in errors) else "invalid_model_output"
        detail = "; ".join(message for _, message in errors)
        raise FrameworkError(code, "Policy current-action contract failed: " + detail)
