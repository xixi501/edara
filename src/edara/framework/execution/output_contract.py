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
AUTHOR_DRAFT_ROLES = frozenset("policy_author_" + kind for kind in AUTHOR_DRAFT_KINDS) | frozenset({
    "contracrow_extract",
    "divergent_ideation",
    "p2_divergent_ideation",
    "evolution_refine",
    "p2_evolve_candidate",
    "p2_idea_revision",
})
CANDIDATE_COMPARISON_ROLES = frozenset({
    "research_candidate_comparator",
    "pairwise_elo",
    "p2_pairwise_elo",
})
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
                        "candidate_comparison" if self.role in CANDIDATE_COMPARISON_ROLES else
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


def _hoist_unclosed_open_dict(payload, errors, contract):
    """Deterministically hoist top-level schema keys accidentally nested inside one unclosed open dict.

    Only applies to unpublished draft contracts (`correction_policy is not None`), never invents
    or edits values, requires a unique open-dict container holding every missing required root key,
    and succeeds only if the hoisted object passes complete schema validation.
    """
    if not errors or not contract.max_format_repairs or (
        contract.correction_policy is None and contract.role != "output_correction"
    ):
        return None
    if not any(err.validator == "required" and not err.path for err in errors):
        return None
    schema = contract.output_schema
    schema_props = schema.get("properties") or {}
    required_root = set(schema.get("required") or ())
    missing_req = required_root - set(payload.keys())
    if not missing_req or not schema_props:
        return None

    matching_parents: list[tuple[str, set[str]]] = []
    for prop_name, prop_schema in schema_props.items():
        child = payload.get(prop_name)
        if not isinstance(child, dict) or not isinstance(prop_schema, dict):
            continue
        # Only open-dict properties (additionalProperties is not False) can accidentally swallow trailing keys.
        if prop_schema.get("additionalProperties") is False:
            continue
        child_declared = set((prop_schema.get("properties") or {}).keys())
        if missing_req <= (set(child.keys()) - child_declared):
            matching_parents.append((prop_name, child_declared))

    if len(matching_parents) != 1:
        return None
    parent_key, child_declared = matching_parents[0]
    candidate = deepcopy(payload)
    child = candidate[parent_key]
    req_hoist = sorted(missing_req)
    opt_candidates = sorted(
        (set(schema_props.keys()) - set(candidate.keys()) - child_declared - missing_req) & set(child.keys())
    )
    hoisted_keys: list[str] = []
    for key in req_hoist:
        candidate[key] = child.pop(key)
        hoisted_keys.append(key)
    for key in opt_candidates:
        val = child.pop(key)
        candidate[key] = val
        if any(err.path and err.path[0] == key for err in _errors(candidate, contract)):
            # Key belongs inside the open dict (e.g. resource_requirements.data) rather than top-level schema.
            del candidate[key]
            child[key] = val
        else:
            hoisted_keys.append(key)
    if not hoisted_keys or _errors(candidate, contract):
        return None
    return candidate, [{"rule": "hoist_unclosed_open_dict", "source_path": [parent_key], "keys": hoisted_keys}]


_PACKET_LIST_INDEX_RE = re.compile(r"^(packet:/.*)/(\d+)$")
_REVIEW_REF_FIELD_KEYS = frozenset({"evidence_ids", "evidence_refs", "artifact_refs", "conflict_refs"})
_STAGE_BOUNDARY_ORDER = (
    "idea_to_method",
    "method_to_proposal",
    "proposal_to_plan",
    "plan_to_execution",
    "result_to_synthesis",
    "study_to_writing",
)
_STAGE_BOUNDARY_INDEX = {name: idx for idx, name in enumerate(_STAGE_BOUNDARY_ORDER)}


def _edit_distance_at_most(a: str, b: str, limit: int) -> int:
    """Return Levenshtein distance between a and b, or limit + 1 if greater."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        row_min = i
        for j, ch_b in enumerate(b, 1):
            cost = 0 if ch_a == ch_b else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > limit:
            return limit + 1
        prev = curr
    return prev[-1]


def _normalize_entailment_unique_id_typo(payload, errors, contract):
    """Recover a single-character typo on a long hash evidence_id in entailment_verify batches.

    Strictly requires:
    - Exact batch cardinality (`len(checks) == len(allowed)`).
    - All already-valid emitted IDs are distinct.
    - Every invalid emitted ID has length >= 12, edit distance == 1 to exactly ONE missing
      expected ID, and edit distance > 2 to every other allowed ID (strict 1-to-1 bijection).
    Never alters verdicts, rationales, or hedged_claims.
    """
    if not errors or not contract.max_format_repairs or contract.role != "entailment_verify":
        return None
    checks = payload.get("checks")
    if not isinstance(checks, list) or not checks:
        return None
    if not all(
        err.validator == "enum"
        and len(err.path) == 3
        and err.path[0] == "checks"
        and isinstance(err.path[1], int)
        and err.path[2] == "evidence_id"
        and isinstance(err.validator_value, list)
        for err in errors
    ):
        return None
    allowed = list(errors[0].validator_value)
    if len(checks) != len(allowed) or len(set(allowed)) != len(allowed):
        return None
    allowed_set = set(allowed)
    invalid_indices = {int(err.path[1]) for err in errors}
    if len(invalid_indices) != len(errors):
        return None
    valid_emitted = [
        checks[i].get("evidence_id")
        for i in range(len(checks))
        if i not in invalid_indices and isinstance(checks[i], dict)
    ]
    if len(valid_emitted) != len(set(valid_emitted)) or not set(valid_emitted).issubset(allowed_set):
        return None
    missing = allowed_set - set(valid_emitted)
    if len(missing) != len(errors):
        return None

    candidate = deepcopy(payload)
    changes: list[dict[str, Any]] = []
    claimed: set[str] = set()
    for err in errors:
        idx = int(err.path[1])
        val = candidate["checks"][idx].get("evidence_id")
        if not isinstance(val, str) or len(val) < 12:
            return None
        matches = [m for m in missing if _edit_distance_at_most(val, m, 1) == 1]
        if len(matches) != 1:
            return None
        target = matches[0]
        if target in claimed:
            return None
        if any(other != target and _edit_distance_at_most(val, other, 2) <= 2 for other in allowed):
            return None
        claimed.add(target)
        candidate["checks"][idx]["evidence_id"] = target
        changes.append({"rule": "entailment_unique_id_typo", "path": list(err.path), "before": val, "after": target})
    if not changes or _errors(candidate, contract):
        return None
    return candidate, changes


_REVIEW_TOPIC_META_REFS = frozenset({
    "packet:/topic/topic",
    "packet:/topic/constraint_policy_version",
    "packet:/topic/contract_version",
    "packet:/topic/version_id",
})


def _normalize_review_ref_errors(payload, errors, contract):
    """Apply strictly bounded, content-preserving reference fixes in review reference fields:
    1. Out-of-range numeric list pointer (e.g. steps/8) -> already-allowed parent list pointer (steps).
    2. Unique 1-2 char typo on long hash evidence_id (`ev-...`, len >= 16) when exactly one allowed
       `ev-...` is within edit distance <= 2 and every other allowed `ev-...` is at distance > 5.
    3. Drop uncataloged `packet:/topic/<meta>` root/metadata aliases (e.g. `packet:/topic/topic`,
       `packet:/topic/constraint_policy_version`) when another valid ref remains or on a `pass` item
       whose schema allows empty `evidence_ids` (full schema validation still enforces any `minItems >= 1`).
    4. Drop an in-scope `requirement:rql-...` criterion key accidentally listed inside `evidence_ids`
       ONLY when it matches a real required criterion key in this review schema AND >=1 other valid ref remains.
    """
    if not errors or not contract.max_format_repairs or contract.role not in {"research_reviewer", "research_arbiter", "output_correction"}:
        return None
    ref_errors = [
        err for err in errors
        if err.validator == "enum"
        and len(err.path) >= 2
        and isinstance(err.path[-1], int)
        and str(err.path[-2]) in _REVIEW_REF_FIELD_KEYS
        and isinstance(err.validator_value, list)
    ]
    if not ref_errors:
        return None
    items_schema = ((contract.output_schema.get("properties") or {}).get("items") or {}) if isinstance(contract.output_schema, dict) else {}
    required_criteria = set(items_schema.get("required") or ()) if isinstance(items_schema, dict) else set()
    candidate = deepcopy(payload)
    changes: list[dict[str, Any]] = []
    touched_lists: list[tuple[dict[str, Any], str]] = []
    removals: dict[int, tuple[dict[str, Any], str, set[int], bool]] = {}

    for err in ref_errors:
        path = list(err.path)
        parent_obj = candidate
        try:
            for step in path[:-2]:
                parent_obj = parent_obj[step]
            list_key = path[-2]
            idx = path[-1]
            lst = parent_obj[list_key]
            val = lst[idx]
        except (KeyError, IndexError, TypeError):
            continue
        if not isinstance(val, str):
            continue
        allowed_list = [a for a in err.validator_value if isinstance(a, str)]
        allowed = set(allowed_list)

        match = _PACKET_LIST_INDEX_RE.match(val)
        if match:
            parent_ref = match.group(1)
            if parent_ref in allowed and f"{parent_ref}/0" in allowed:
                lst[idx] = parent_ref
                touched_lists.append((parent_obj, list_key))
                changes.append({"rule": "packet_list_parent_ref", "path": path, "before": val, "after": parent_ref})
                continue

        if val.startswith("ev-") and len(val) >= 16:
            ev_allowed = [a for a in allowed_list if a.startswith("ev-") and len(a) >= 16]
            close = [a for a in ev_allowed if _edit_distance_at_most(val, a, 2) <= 2]
            if len(close) == 1:
                target = close[0]
                if all(other == target or _edit_distance_at_most(val, other, 5) > 5 for other in ev_allowed):
                    lst[idx] = target
                    touched_lists.append((parent_obj, list_key))
                    changes.append({"rule": "review_unique_evidence_id_typo", "path": path, "before": val, "after": target})
                    continue

        if val in _REVIEW_TOPIC_META_REFS:
            other_valid = sum(
                1 for j, item in enumerate(lst) if j != idx and isinstance(item, str) and item in allowed
            )
            allow_empty_pass = (
                list_key == "evidence_ids"
                and isinstance(parent_obj, dict)
                and parent_obj.get("verdict") == "pass"
            )
            if other_valid >= 1 or allow_empty_pass:
                bucket = removals.setdefault(id(lst), (parent_obj, list_key, set(), allow_empty_pass))
                bucket[2].add(idx)
                changes.append({"rule": "drop_noncatalog_topic_root_ref", "path": path, "before": val, "after": None})
                continue

        if val.startswith("requirement:rql-") and val in required_criteria and list_key == "evidence_ids":
            other_valid = sum(
                1 for j, item in enumerate(lst) if j != idx and isinstance(item, str) and item in allowed
            )
            if other_valid >= 1:
                bucket = removals.setdefault(id(lst), (parent_obj, list_key, set(), False))
                bucket[2].add(idx)
                changes.append({"rule": "drop_noncatalog_requirement_alias_ref", "path": path, "before": val, "after": None})

    for _, (parent_obj, list_key, idxs, allow_empty) in removals.items():
        kept = [item for i, item in enumerate(parent_obj[list_key]) if i not in idxs]
        if not kept and not allow_empty:
            return None
        parent_obj[list_key] = kept
        touched_lists.append((parent_obj, list_key))

    seen_ids: set[int] = set()
    for parent_obj, list_key in touched_lists:
        lst = parent_obj[list_key]
        if id(lst) in seen_ids:
            continue
        seen_ids.add(id(lst))
        parent_obj[list_key] = list(dict.fromkeys(lst))
    if not changes:
        return None
    return candidate, changes


def _fill_pass_empty_review_lists(payload, errors, contract):
    """Populate omitted empty arrays (`evidence_ids`, `required_changes`) ONLY on passing review items.

    Full schema validation still runs afterward and enforces any `minItems >= 1` requirement
    (e.g. `grounding`), so evidence obligations are never weakened.
    """
    if not errors or not contract.max_format_repairs or contract.role not in {"research_reviewer", "output_correction"}:
        return None
    candidate = deepcopy(payload)
    changes: list[dict[str, Any]] = []
    for err in errors:
        if err.validator != "required" or len(err.path) != 2 or err.path[0] != "items":
            continue
        crit = err.path[1]
        items_obj = candidate.get("items")
        if not isinstance(items_obj, dict) or not isinstance(items_obj.get(crit), dict):
            continue
        entry = items_obj[crit]
        if entry.get("verdict") != "pass":
            continue
        m = re.match(r"^'(evidence_ids|required_changes)' is a required property$", str(err.message))
        if not m:
            continue
        missing_key = m.group(1)
        if missing_key not in entry:
            entry[missing_key] = []
            changes.append({"rule": "review_pass_empty_lists", "path": ["items", crit, missing_key], "value": []})
    if not changes:
        return None
    return candidate, changes


def _normalize_packet_list_parent_refs(payload, errors, contract):
    """Map off-by-one/out-of-range numeric list pointers to their already-allowed parent list pointer."""
    res = _normalize_review_ref_errors(payload, errors, contract)
    if res is None:
        return None
    cand, ch = res
    if _errors(cand, contract):
        return None
    return cand, ch


def _normalize_carried_limit_required_by(payload, errors, contract):
    """Advance an earlier canonical stage boundary in carried_limits[].required_by to the nearest
    allowed downstream boundary for this stage (e.g. 'plan_to_execution' -> 'result_to_synthesis'
    at experiment_plan review).

    Never alters verdicts, risk, rationale, required_changes, or non-canonical values, and only
    succeeds when the resulting object passes complete schema validation.
    """
    if not errors or not contract.max_format_repairs or contract.role not in {"research_reviewer", "research_arbiter", "output_correction"}:
        return None
    limit_errors = [
        err for err in errors
        if err.validator == "enum"
        and len(err.path) == 3
        and err.path[0] == "carried_limits"
        and isinstance(err.path[1], int)
        and err.path[2] == "required_by"
        and isinstance(err.validator_value, list)
    ]
    if not limit_errors:
        return None
    candidate = deepcopy(payload)
    changes: list[dict[str, Any]] = []
    for err in limit_errors:
        idx = err.path[1]
        entry = candidate["carried_limits"][idx]
        val = entry.get("required_by")
        if not isinstance(val, str) or val not in _STAGE_BOUNDARY_INDEX:
            return None
        val_idx = _STAGE_BOUNDARY_INDEX[val]
        allowed_ranked = sorted(
            (_STAGE_BOUNDARY_INDEX[a], a)
            for a in err.validator_value
            if isinstance(a, str) and a in _STAGE_BOUNDARY_INDEX
        )
        if not allowed_ranked:
            return None
        next_allowed = next((name for rank, name in allowed_ranked if rank >= val_idx), None)
        if next_allowed is None:
            return None
        entry["required_by"] = next_allowed
        changes.append({"rule": "carried_limit_boundary_advance", "path": list(err.path), "before": val, "after": next_allowed})
    if not changes:
        return None
    return candidate, changes


_ECHOED_ENVELOPE_METADATA_KEYS = frozenset({"role", "stage", "packet_version", "schema_version", "reviewer_id"})


def _unwrap_payload_envelope(payload, errors, contract):
    """Unwrap {'payload': {...}, <optional echoed role/stage>} when a reviewer echoes the transport envelope."""
    if (
        not errors
        or not contract.max_format_repairs
        or contract.role not in {"research_reviewer", "research_arbiter", "output_correction"}
        or not isinstance(payload, dict)
        or not isinstance(payload.get("payload"), dict)
    ):
        return None
    schema = contract.output_schema if isinstance(contract.output_schema, dict) else {}
    top_props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    if "payload" in top_props:
        return None
    extra_keys = set(payload.keys()) - {"payload"}
    if not extra_keys.issubset(_ECHOED_ENVELOPE_METADATA_KEYS):
        return None
    candidate = deepcopy(payload["payload"])
    changes = [{"rule": "unwrap_payload_envelope", "dropped_envelope_keys": sorted(extra_keys)}]
    return candidate, changes


def _wrap_top_level_review_items(payload, errors, contract):
    """Wrap top-level criterion dicts into {'items': {...}} when a reviewer omits the outer 'items' envelope.

    Only moves keys that explicitly match schema.properties['items'].properties (or required) and have dict values,
    preserves valid top-level keys (such as 'carried_limits'), never invents or alters verdicts/reasons/evidence IDs.
    """
    if (
        not errors
        or not contract.max_format_repairs
        or contract.role not in {"research_reviewer", "research_arbiter", "output_correction"}
        or not isinstance(payload, dict)
        or "items" in payload
    ):
        return None
    schema = contract.output_schema if isinstance(contract.output_schema, dict) else {}
    top_props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    top_required = schema.get("required") if isinstance(schema.get("required"), list) else []
    if "items" not in top_required or "items" not in top_props:
        return None
    items_schema = top_props.get("items")
    if not isinstance(items_schema, dict) or items_schema.get("type") != "object":
        return None
    item_props = items_schema.get("properties") if isinstance(items_schema.get("properties"), dict) else {}
    item_req = set(items_schema.get("required") or ()) if isinstance(items_schema.get("required"), list) else set()
    allowed_item_keys = set(item_props.keys()) | item_req
    if not allowed_item_keys:
        return None
    allowed_top_keys = set(top_props.keys()) - {"items"}
    moved_items: dict = {}
    remaining_top: dict = {}
    for k, v in payload.items():
        if k in allowed_item_keys and isinstance(v, dict):
            moved_items[k] = deepcopy(v)
        elif k in allowed_top_keys:
            remaining_top[k] = deepcopy(v)
        else:
            return None
    if not moved_items:
        return None
    candidate = {"items": moved_items, **remaining_top}
    changes = [{"rule": "wrap_top_level_review_items", "wrapped_keys": sorted(moved_items.keys())}]
    return candidate, changes


def _normalize_review_unique_requirement_key_typo(payload, errors, contract):
    """Recover a uniquely identifiable 1-2 char typo or ellipsis-truncated suffix on `requirement:rql-<24hex>` keys.

    Strictly requires:
    - Target key is missing from `payload['items']` and required by schema.
    - Either (a) edit distance <= 2 to a UNIQUE missing `requirement:rql-` key with every other expected
      `requirement:rql-` key at edit distance > 5, OR (b) an ellipsis-truncated key (`...` / `…`) whose
      hex body shares >= 12 leading hex chars (48 bits) with a UNIQUE missing `requirement:rql-` key and
      zero other expected `requirement:rql-` keys share the first 8 hex chars.
    Never alters verdicts, reasons, evidence_ids, or required_changes.
    """
    if (
        not errors
        or not contract.max_format_repairs
        or contract.role not in {"research_reviewer", "research_arbiter", "output_correction"}
        or not isinstance(payload, dict)
        or not isinstance(payload.get("items"), dict)
    ):
        return None
    items_schema = ((contract.output_schema.get("properties") or {}).get("items") or {})
    if not isinstance(items_schema, dict):
        return None
    expected_keys = [
        k for k in (items_schema.get("required") or ())
        if isinstance(k, str) and k.startswith("requirement:rql-")
    ]
    if not expected_keys:
        return None
    expected_all = set(items_schema.get("required") or ()) | set((items_schema.get("properties") or {}).keys())
    items = payload["items"]
    missing_rql = [k for k in expected_keys if k not in items]
    extra_rql = [k for k in items if isinstance(k, str) and k.startswith("requirement:rql-") and k not in expected_all]
    if not missing_rql or not extra_rql:
        return None

    prefix_tag = "requirement:rql-"
    candidate = deepcopy(payload)
    changes: list[dict[str, Any]] = []
    claimed: set[str] = set()

    for bad_key in extra_rql:
        target: str | None = None
        # Case A: Full-length key with 1-2 char typo
        if len(bad_key) >= len(prefix_tag) + 12 and not bad_key.endswith(("...", "…")):
            close = [m for m in missing_rql if m not in claimed and _edit_distance_at_most(bad_key, m, 2) <= 2]
            if len(close) == 1:
                cand = close[0]
                if all(other == cand or _edit_distance_at_most(bad_key, other, 5) > 5 for other in expected_keys):
                    target = cand
        # Case B: Ellipsis-truncated key (e.g. 'requirement:rql-34aee02fd4caa05e02...')
        if target is None and bad_key.endswith(("...", "…")):
            stem_hex = bad_key[len(prefix_tag):].rstrip(".…")
            if len(stem_hex) >= 12:
                def _lcp(a: str, b: str) -> int:
                    n = 0
                    for ca, cb in zip(a, b):
                        if ca != cb:
                            break
                        n += 1
                    return n

                matches = [
                    m for m in missing_rql
                    if m not in claimed and _lcp(stem_hex, m[len(prefix_tag):]) >= 12
                ]
                if len(matches) == 1:
                    cand = matches[0]
                    head8 = stem_hex[:8]
                    if all(other == cand or not other[len(prefix_tag):].startswith(head8) for other in expected_keys):
                        target = cand
        if target is None:
            continue
        claimed.add(target)
        candidate["items"][target] = candidate["items"].pop(bad_key)
        changes.append({
            "rule": "review_unique_requirement_key_typo",
            "path": ["items", bad_key],
            "before": bad_key,
            "after": target,
        })
    if not changes:
        return None
    return candidate, changes


def _candidate(payload, errors, contract):
    hoisted = _hoist_unclosed_open_dict(payload, errors, contract)
    if hoisted is not None:
        return hoisted
    if errors and contract.max_format_repairs and contract.role in {"research_reviewer", "research_arbiter", "output_correction"}:
        cur = deepcopy(payload)
        cur_errors = errors
        accum_changes: list[dict[str, Any]] = []
        for step_fn in (
            _unwrap_payload_envelope,
            _wrap_top_level_review_items,
            _normalize_review_unique_requirement_key_typo,
            _fill_pass_empty_review_lists,
            _normalize_review_ref_errors,
            _normalize_carried_limit_required_by,
        ):
            if not cur_errors:
                break
            step_res = step_fn(cur, cur_errors, contract)
            if step_res is not None:
                cur, step_changes = step_res
                accum_changes.extend(step_changes)
                cur_errors = _errors(cur, contract)
        if accum_changes and not cur_errors:
            return cur, accum_changes
    entailment_ids = _normalize_entailment_unique_id_typo(payload, errors, contract)
    if entailment_ids is not None:
        return entailment_ids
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


_REPAIR_RECOVERY_PROTOCOLS = {
    "packet_list_parent_ref": "output-packet-list-parent-ref/v1",
    "entailment_unique_id_typo": "output-entailment-id-typo/v1",
    "carried_limit_boundary_advance": "output-carried-limit-boundary/v1",
    "wrap_top_level_review_items": "output-review-items-envelope/v1",
    "unwrap_payload_envelope": "output-payload-envelope/v1",
    "review_unique_evidence_id_typo": "output-review-id-typo/v1",
    "drop_noncatalog_topic_root_ref": "output-review-topic-root-ref/v1",
    "review_pass_empty_lists": "output-review-pass-empty-lists/v1",
    "review_unique_requirement_key_typo": "output-review-rql-key-typo/v1",
    "drop_noncatalog_requirement_alias_ref": "output-review-requirement-alias-ref/v1",
}


def decode_output(raw: dict, contract: OutputContract) -> dict:
    """Validate one saved object; semantic validation remains the caller's job."""
    payload, metadata, changes = _project(raw, contract)
    original_error = _describe(_errors(raw, contract))
    errors = _errors(payload, contract)
    recovery_protocol: str | None = None
    if errors:
        candidate = _candidate(payload, errors, contract)
        if candidate is not None:
            payload, repairs = candidate
            changes.extend(repairs)
            for rep in repairs:
                proto = _REPAIR_RECOVERY_PROTOCOLS.get(str(rep.get("rule") or ""))
                if proto:
                    recovery_protocol = proto
                    break
        else:
            attempts = [{"kind": "local", "changes": changes}] if changes else []
            raise OutputIssue(_describe(errors), original_error=original_error, recovery_attempts=attempts,
                              final_reason=_describe(errors))
    result = {"payload": payload, "metadata": metadata, "changes": changes, "original_error": original_error}
    if recovery_protocol:
        result["recovery_protocol"] = recovery_protocol
    return result
