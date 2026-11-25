"""Frozen output schemas and explicit, local, content-preserving repairs."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from functools import lru_cache
from typing import Any, Literal

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ConfigDict, Field, model_validator
from referencing import Registry
from referencing.exceptions import NoSuchResource

from ..domain.contracts import Contract, FrameworkError


class _FrozenDict(dict):
    def _deny(self, *args, **kwargs):
        raise TypeError("Output contract data is frozen")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _deny

    def __deepcopy__(self, memo):
        return self


class _FrozenList(list):
    def _deny(self, *args, **kwargs):
        raise TypeError("Output contract data is frozen")

    __setitem__ = __delitem__ = append = clear = extend = insert = pop = remove = reverse = sort = __iadd__ = __imul__ = _deny

    def __deepcopy__(self, memo):
        return self


def _freeze(value):
    if isinstance(value, (_FrozenDict, _FrozenList)):
        return value
    if isinstance(value, dict):
        return _FrozenDict({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(_freeze(item) for item in value)
    return value


def _json_copy(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def strict_equal(left: Any, right: Any) -> bool:
    """Compare JSON values without numeric coercion or array reordering."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(strict_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(strict_equal(a, b) for a, b in zip(left, right))
    if type(left) is not type(right):
        return False
    return left == right


_ANNOTATIONS = {"$schema", "$defs", "definitions", "$comment", "title", "description", "default",
                "examples", "deprecated", "readOnly", "writeOnly"}
_SCHEMA_MAPS = {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
_SCHEMA_LISTS = {"allOf", "anyOf", "oneOf", "prefixItems"}
_SCHEMA_VALUES = {"additionalProperties", "items", "contains", "propertyNames", "not", "if", "then",
                  "else", "unevaluatedProperties", "unevaluatedItems"}
_RULES = {"unknown_top_level_null", "singleton_array", "frozen_constant_fields"}
_FORMATS = FormatChecker()


def _reference(root, reference):
    if not isinstance(reference, str) or not (reference == "#" or reference.startswith("#/")):
        raise ValueError("Output schema references must be local JSON Pointers")
    value = root
    for part in reference[2:].split("/") if reference != "#" else ():
        if re.search(r"~(?![01])", part):
            raise ValueError("Invalid JSON Pointer escape")
        key = part.replace("~1", "/").replace("~0", "~")
        try:
            value = value[int(key)] if isinstance(value, list) else value[key]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ValueError(f"Unresolved output schema reference: {reference}") from error
    if not isinstance(value, (dict, bool)):
        raise ValueError("Output schema reference must identify a schema")
    return value


def _prepare_schema(schema):
    encoded = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    # Cache only immutable schema compilation, never payloads, eligibility or
    # database facts. Large schemas remain supported without retaining them.
    if len(encoded.encode("utf-8")) > 1_048_576:
        return _compile_schema(json.loads(encoded))
    return _compiled_schema(encoded)


@lru_cache(maxsize=32)
def _compiled_schema(encoded):
    return _freeze(_compile_schema(json.loads(encoded)))


def _compile_schema(schema):
    root = _json_copy(schema)
    references = []

    def visit(node, close_objects=True):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise ValueError("Output subschema must be an object or boolean")
        # The contains validator consumes these sibling keywords itself.
        supported = ((set(Draft202012Validator.VALIDATORS) - {"$dynamicRef"}) | _ANNOTATIONS | _SCHEMA_VALUES
                     | {'minContains', 'maxContains'})
        unknown = set(node) - supported
        if unknown:
            raise ValueError(f"Unsupported output schema keywords: {sorted(unknown)}")
        if "$schema" in node and node["$schema"] not in {
                "https://json-schema.org/draft/2020-12/schema", "https://json-schema.org/draft/2020-12/schema#"}:
            raise ValueError("Output schemas must use JSON Schema draft 2020-12")
        if "$ref" in node:
            references.append(node["$ref"])
        if "format" in node and node["format"] not in _FORMATS.checkers:
            raise ValueError(f"Unsupported output schema format: {node['format']}")
        if "pattern" in node:
            re.compile(node["pattern"])
        for pattern in node.get("patternProperties", {}):
            re.compile(pattern)
        types = node.get("type", ())
        object_schema = types == "object" or "object" in types or "properties" in node or "patternProperties" in node
        if close_objects and "additionalProperties" not in node:
            if "allOf" in node or (object_schema and {"if", "then", "else"} & node.keys()):
                node.setdefault("unevaluatedProperties", False)
            elif object_schema:
                node["additionalProperties"] = False
        for keyword in _SCHEMA_MAPS & node.keys():
            for child in node[keyword].values():
                visit(child, close_objects=keyword != "dependentSchemas")
        for keyword in _SCHEMA_LISTS & node.keys():
            for child in node[keyword]:
                visit(child, close_objects=keyword != "allOf")
        for keyword in _SCHEMA_VALUES & node.keys():
            visit(node[keyword], close_objects=keyword not in {"if", "then", "else", "not"})

    Draft202012Validator.check_schema(root)
    visit(root)
    for reference in references:
        _reference(root, reference)
    Draft202012Validator.check_schema(root)
    return root


# Only unpublished delegated drafts have scientific completion authority.
# Register a role once; schemas for assessments/Reviews alone grant no retry.
AUTHOR_DRAFT_KINDS = ("idea", "method", "proposal", "experiment_plan")
AUTHOR_DRAFT_ROLES = frozenset("policy_author_" + kind for kind in AUTHOR_DRAFT_KINDS)
SOURCE_DRAFT_ROLES = frozenset({"link", "atom_evidence_screen", "atom_evidence_sections", "atom_evidence_relations"})


class CorrectionPolicy(Contract):
    """New, explicit authority for an uncommitted task; never inherited by children."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: Literal["output-correction/v1", "output-correction/v2", "output-correction/v3", "output-correction/v4"] = "output-correction/v1"
    mode: Literal["policy_task", "author_draft", "source_draft", "preparation_task", "candidate_comparison", "item_completion", "review_completion"]
    max_attempts: Literal[1, 2] = 2

    @model_validator(mode="after")
    def bound_mode(self):
        expected = (("output-correction/v4", 2) if self.mode == 'review_completion' and self.version == 'output-correction/v4' else
                    ("output-correction/v3", 1) if self.mode == "review_completion" else
                    ("output-correction/v2", 1) if self.mode == "item_completion" else ("output-correction/v1", 2))
        if (self.version, self.max_attempts) != expected:
            raise ValueError("Item/review completion each has one explicit versioned attempt; original v1 modes retain two")
        return self


class OutputContract(Contract):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    version: Literal["structured-output/v1", "structured-output/v2"] = "structured-output/v1"
    role: str = Field(min_length=1)
    output_schema: dict[str, Any] = Field(alias="schema")
    semantic_validator: str = Field(min_length=1)
    metadata_echoes: dict[str, Any] = Field(default_factory=dict)
    list_note_aliases: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    representation_rules: tuple[str, ...] = ("unknown_top_level_null",)
    max_format_repairs: Literal[0, 1] = 1
    correction_policy: CorrectionPolicy | None = Field(default=None, exclude_if=lambda value: value is None)
    wire_version: Literal["schema-only/v1", "selection-catalog/v1", "packet-schema/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    reference_aliases: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    reference_fields: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def freeze_contract(self):
        if self.correction_policy:
            expected = ("policy_task" if self.role == "policy_selection" else
                        "author_draft" if self.role in AUTHOR_DRAFT_ROLES else
                        "source_draft" if self.role in SOURCE_DRAFT_ROLES else
                        "preparation_task" if self.role == "preparation_step" else
                        "candidate_comparison" if self.role == "research_candidate_comparator" else
                        "item_completion" if self.role == "topic_paper_selection" else
                        "review_completion" if self.role == "topic_core_review" else None)
            if self.version != "structured-output/v2" or self.correction_policy.mode != expected:
                raise ValueError("Only explicit v2 Policy, design author, source draft or preparation tasks permit model correction")
        if set(self.representation_rules) - _RULES:
            raise ValueError("Unsupported output representation rule")
        if len(self.representation_rules) != len(set(self.representation_rules)):
            raise ValueError("Output representation rules must be unique")
        object.__setattr__(self, "output_schema", _freeze(_prepare_schema(self.output_schema)))
        object.__setattr__(self, "metadata_echoes", _freeze(_json_copy(self.metadata_echoes)))
        for source, target in self.list_note_aliases.items():
            if not source.startswith("/") or not target.startswith("/") or source != target + "_note":
                raise ValueError("A list note must explicitly name its original list field")
        object.__setattr__(self, "list_note_aliases", _freeze(_json_copy(self.list_note_aliases)))
        if bool(self.reference_aliases) != bool(self.reference_fields):
            raise ValueError("Reference aliases require explicit output positions")
        if any(not path.startswith("/") for path in self.reference_fields):
            raise ValueError("Reference positions must be absolute field paths")
        object.__setattr__(self, "reference_aliases", _freeze(_json_copy(self.reference_aliases)))
        return self


class OutputIssue(FrameworkError):
    def __init__(self, message: str, *, classification="schema", original_error=None,
                 recovery_attempts=None, final_reason=None):
        reason = final_reason or message
        super().__init__("output_contract_blocked", reason)
        self.diagnostics = {"classification": classification, "original_error": original_error or message,
                            "recovery_attempts": recovery_attempts or [], "final_reason": reason}


def _deny_retrieval(uri):
    raise NoSuchResource(ref=uri)


def _validator(contract):
    return Draft202012Validator(contract.output_schema, format_checker=_FORMATS,
                                registry=Registry(retrieve=_deny_retrieval))


def _errors(payload, contract):
    try:
        return sorted(_validator(contract).iter_errors(payload), key=lambda error: repr(list(error.path)))
    except (RecursionError, ValueError) as error:
        raise OutputIssue(str(error), final_reason="Output schema could not be evaluated") from error


def _describe(errors):
    return "; ".join(f"{list(error.path)!r}: {error.message} [{error.validator}]" for error in errors) or None


def _declared(key, node, root, visited=()):
    if node is True:
        return True
    if node is False or id(node) in visited:
        return False
    visited = (*visited, id(node))
    if key in node.get("properties", {}) or key in node.get("required", ()):
        return True
    if any(isinstance(value, dict) and key in value for value in [node.get("const"), *node.get("enum", ())]):
        return True
    if any(re.search(pattern, key) for pattern in node.get("patternProperties", {})):
        return True
    if "additionalProperties" in node and node["additionalProperties"] is not False:
        return True
    if "unevaluatedProperties" in node and node["unevaluatedProperties"] is not False:
        return True
    if "$ref" in node and _declared(key, _reference(root, node["$ref"]), root, visited):
        return True
    children = [child for keyword in ("allOf", "anyOf", "oneOf") for child in node.get(keyword, ())]
    children.extend(node[keyword] for keyword in ("if", "then", "else") if keyword in node)
    children.extend(node.get("dependentSchemas", {}).values())
    if any(_declared(key, child, root, visited) for child in children):
        return True
    # An unconstrained schema allows arbitrary scientific content. It cannot
    # authorize treating that content as an unknown field or protocol echo.
    return not ({"type", "properties", "patternProperties", "additionalProperties", "unevaluatedProperties",
                 "$ref", "const", "enum", "allOf", "anyOf", "oneOf"} & node.keys())


def _check_json(value):
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValueError("Output JSON object keys must be strings")
        for item in value.values():
            _check_json(item)
    elif type(value) is list:
        for item in value:
            _check_json(item)
    elif type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("Output must contain only JSON values")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Output numbers must be finite")


def scientific_field_declared(contract: OutputContract | dict, key: str) -> bool:
    """Whether any allowed schema branch owns this top-level scientific key."""
    contract = OutputContract.model_validate(contract)
    return _declared(key, contract.output_schema, contract.output_schema)


def _path_declared(path, node, root, visited=()):
    if isinstance(node, bool):
        return node
    if len(path) == 1:
        return _declared(path[0], node, root)
    if "$ref" in node and node["$ref"] not in visited:
        if _path_declared(path, _reference(root, node["$ref"]), root, (*visited, node["$ref"])):
            return True
    for combinator in ("oneOf", "anyOf", "allOf"):
        if any(_path_declared(path, branch, root, visited) for branch in node.get(combinator, ())):
            return True
    if path[0] in node.get("properties", {}):
        return _path_declared(path[1:], node["properties"][path[0]], root, visited)
    return bool(node.get("additionalProperties") is True)


def payload_snapshot(payload: Any) -> str:
    """Snapshot exact JSON contents; only object key order is insignificant."""
    _check_json(payload)
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _project(raw, contract):
    try:
        if type(raw) is not dict:
            raise ValueError("Output must be a JSON object")
        _check_json(raw)
    except ValueError as error:
        raise OutputIssue(str(error), classification="json") from error
    payload, metadata, changes = deepcopy(raw), {}, []
    if 'frozen_constant_fields' in contract.representation_rules:
        for key, field in contract.output_schema.get('properties', {}).items():
            if isinstance(field, dict) and 'const' in field and key not in payload:
                payload[key] = _json_copy(field['const'])
                changes.append({'rule': 'frozen_constant_field', 'path': [key], 'value': payload[key]})
        if changes:
            metadata['system_bindings'] = deepcopy(changes)
    if (contract.semantic_validator == 'review-reference-completion/v1'
            and isinstance(payload.get('additions'), list)):
        branches = (
            ((contract.output_schema.get('properties') or {}).get('additions') or {})
            .get('items', {})
            .get('oneOf', ())
        )
        by_crit = {
            b['properties']['criterion']['const']: b
            for b in branches
            if isinstance(b, dict)
            and isinstance((b.get('properties') or {}).get('criterion'), dict)
            and 'const' in b['properties']['criterion']
        }
        for idx, item in enumerate(payload['additions']):
            if not isinstance(item, dict) or not isinstance(item.get('route'), dict):
                continue
            branch = by_crit.get(item.get('criterion'))
            route_props = (((branch or {}).get('properties') or {}).get('route') or {}).get('properties') or {}
            for r_key, r_field in route_props.items():
                if isinstance(r_field, dict) and 'const' in r_field and r_key not in item['route']:
                    item['route'][r_key] = _json_copy(r_field['const'])
                    changes.append({
                        'rule': 'frozen_constant_field',
                        'path': ['additions', idx, 'route', r_key],
                        'value': item['route'][r_key],
                    })
    for key, value in raw.items():
        if _declared(key, contract.output_schema, contract.output_schema):
            continue
        if key in contract.metadata_echoes:
            if not strict_equal(value, _json_copy(contract.metadata_echoes[key])):
                raise OutputIssue(f"Metadata echo does not match frozen contract: {key}",
                                  classification="metadata_mismatch")
            metadata[key] = payload.pop(key)
            changes.append({"rule": "metadata_echo", "path": [key], "value": deepcopy(value)})
        elif value is None and "unknown_top_level_null" in contract.representation_rules:
            payload.pop(key)
            changes.append({"rule": "unknown_top_level_null", "path": [key], "value": None})
    for source, target in contract.list_note_aliases.items():
        source_parts = [key.replace("~1", "/").replace("~0", "~") for key in source.split("/")[1:]]
        target_parts = [key.replace("~1", "/").replace("~0", "~") for key in target.split("/")[1:]]
        if _path_declared(source_parts, contract.output_schema, contract.output_schema):
            continue
        parent = payload
        for key in source_parts[:-1]:
            parent = parent.get(key) if isinstance(parent, dict) else None
        if not isinstance(parent, dict) or source_parts[-1] not in parent:
            continue
        note, values = parent[source_parts[-1]], parent.get(target_parts[-1])
        if not isinstance(note, str) or not note.strip() or not isinstance(values, list):
            raise OutputIssue("A declared note requires nonempty text and an existing list: " + source,
                              classification="representation")
        # Preserve every original list entry and the complete note verbatim.
        index = len(values)
        values.append(note)
        del parent[source_parts[-1]]
        changes.append({"rule": "list_note_append", "source_path": source, "target_path": target,
                        "index": index, "value": note})
    if contract.reference_aliases:
        from ..research.references import project_references
        payload, references = project_references(payload, contract.reference_aliases, contract.reference_fields)
        changes.extend(references)
    return payload, metadata, changes


def _candidate(payload, errors, contract):
    if not errors or not contract.max_format_repairs or "singleton_array" not in contract.representation_rules:
        return None
    candidate, changes = deepcopy(payload), []
    for error in errors:
        # Union branches, missing fields, wrong scalar types, and unknown keys
        # cannot authorize a container change. Never split or rewrite an ID.
        if error.validator != "type" or error.validator_value != "array" or not error.path:
            return None
        path = list(error.path)
        parent = candidate
        for key in path[:-1]:
            parent = parent[key]
        value = parent[path[-1]]
        if value is None or isinstance(value, list):
            return None
        parent[path[-1]] = [value]
        changes.append({"rule": "singleton_array", "path": path, "before": deepcopy(value),
                        "after": deepcopy(parent[path[-1]])})
    if _errors(candidate, contract):
        return None
    return candidate, changes


def format_candidate(raw: dict, contract: OutputContract) -> dict | None:
    """Return a fully validated local representation candidate, or no repair."""
    try:
        payload, metadata, changes = _project(raw, contract)
        errors = _errors(payload, contract)
        if not errors and changes:
            return {"expected_payload": payload, "metadata": metadata, "changes": changes,
                    "original_error": _describe(_errors(raw, contract))}
        candidate = _candidate(payload, errors, contract)
        if candidate is None:
            return None
        expected, repairs = candidate
        return {"expected_payload": expected, "metadata": metadata, "changes": changes + repairs,
                "original_error": _describe(errors)}
    except OutputIssue:
        return None


def decode_output(raw: dict, contract: OutputContract) -> dict:
    """Validate one saved object; semantic validation remains the caller's job."""
    payload, metadata, changes = _project(raw, contract)
    original_error = _describe(_errors(raw, contract))
    errors = _errors(payload, contract)
    if errors:
        candidate = _candidate(payload, errors, contract)
        if candidate is not None:
            payload, repairs = candidate
            changes.extend(repairs)
        else:
            attempts = [{"kind": "local", "changes": changes}] if changes else []
            raise OutputIssue(_describe(errors), original_error=original_error, recovery_attempts=attempts,
                              final_reason=_describe(errors))
    return {"payload": payload, "metadata": metadata, "changes": changes, "original_error": original_error}
