"""One classification of model shape failures and non-operative explanations."""
from __future__ import annotations

from copy import deepcopy
from jsonschema import Draft202012Validator


EXPLANATORY_SELECTION_FIELDS = frozenset({
    "uncertainty", "uncertainties", "limitations", "notes", "comments", "rationale", "explanation", "caveats",
    "strengths", "weaknesses", "risks", "assumptions",
})
_NON_EXPLANATORY_NAMES = frozenset({
    "target", "target_ref", "target_version", "expected_head", "parent_versions", "parent_refs",
    "budget_microusd", "family_id", "contract_version", "mandate_version", "observation_id",
    "execution_id", "job_id", "parameters", "action_contract_version", "input_contract_version",
    "review_policy_version", "section_refs", "page",
    "verdict", "decision", "status", "qualification", "eligible", "evidence_refs", "source_refs",
    "candidate_ref", "comparison_refs", "requirements", "required_changes", "prerequisites",
    "output_requirements", "carried_limits", "permission", "permissions", "grant", "grants", "budget",
})
_NON_EXPLANATORY_TOKENS = frozenset({
    "budget", "grant", "grants", "permission", "permissions", "authorization", "verdict",
    "requirement", "requirements", "prerequisite", "prerequisites", "id", "ids", "ref", "refs",
})


def is_explanatory_selection_path(path):
    parts = tuple(path) if isinstance(path, (tuple, list)) else tuple(
        path.strip("/").split("/") if "/" in path else path.split("."))
    if not parts:
        return False
    name = str(parts[-1])
    base = name.removesuffix("_notes").removesuffix("_note")
    named_note = (base != name and base and base not in _NON_EXPLANATORY_NAMES
                  and not set(base.split("_")) & _NON_EXPLANATORY_TOKENS)
    if name not in EXPLANATORY_SELECTION_FIELDS and not named_note:
        return False
    parent = tuple(str(part) for part in parts[:-1])
    return (parent == ("research_task",) or
            len(parent) == 3 and parent[:2] == ("research_task", "comparison") and parent[2].isdigit() or
            len(parent) == 5 and parent[:2] == ("research_task", "comparison") and parent[2].isdigit()
            and parent[3] == "criteria" and parent[4].isdigit())


def is_explanatory_selection_value(value):
    return isinstance(value, str) or isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value)


def task_failure_diagnostics(error, task, *, action):
    """Typed consumers and output recovery agree about extra-field handling."""
    failures = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        path = ["research_task", *item["loc"]]
        value = task
        try:
            for part in item["loc"]:
                value = value[part]
        except (KeyError, IndexError, TypeError):
            value = None
        extra = item["type"] == "extra_forbidden"
        explanation = (extra and action == "select_candidate" and is_explanatory_selection_path(path)
                       and is_explanatory_selection_value(value))
        failures.append({"code": "task_shape_invalid", "field_path": ".".join(map(str, path)),
            "expected": item["msg"], "actual_ref_kind": None, "correctable": True,
            "local_recovery": explanation,
            "allowed_changes": ["task_fields_declared_by_frozen_offer"] if not extra else
                               ["preserve_scoped_explanation"] if explanation else ["preserve_undeclared_metadata"]})
    local = bool(failures) and all(f["local_recovery"] for f in failures)
    permitted = bool(failures) and all(f["correctable"] for f in failures)
    return {"classification": "task_contract", "failures": failures,
            "correctable": permitted, "local_recovery": local,
            "next_action": "preserve_explanation" if local else
                           "correct_task_within_original_offer" if permitted else "inspect_consumer_contract"}


def selected_schema(value, schema):
    """Select by the declared Offer discriminator, never by the fewest errors."""
    branches = schema.get("oneOf", schema.get("anyOf"))
    if branches and isinstance(value, dict) and "offer_id" in value:
        matches = [node for node in branches if value["offer_id"] in
                   node.get("properties", {}).get("offer_id", {}).get("enum", [])]
        if len(matches) == 1:
            return {**matches[0], "$defs": schema.get("$defs", {})}
    return schema


def _resolved(node, root):
    seen = set()
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if ref in seen or not ref.startswith("#/"):
            return node
        seen.add(ref)
        node = root
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def unknown_fields(value, schema):
    root = selected_schema(value, schema)
    found = []

    def visit(item, node, path):
        node = _resolved(node, root)
        if not isinstance(node, dict):
            return
        branches = node.get("oneOf", node.get("anyOf"))
        if branches:
            # Scalar representation unions contain no named objects. For an
            # object union, only an actually valid branch grants field meaning.
            valid = [branch for branch in branches if Draft202012Validator(
                {**branch, "$defs": root.get("$defs", {})}).is_valid(item)]
            if len(valid) == 1:
                visit(item, valid[0], path)
            elif isinstance(item, dict):
                known = set().union(*(set(_resolved(b, root).get("properties", {}))
                                      for b in branches if isinstance(_resolved(b, root), dict)))
                found.extend(([*path, key], child) for key, child in item.items()
                             if key not in known and (child is not None or bool(path)))
            return
        if isinstance(item, dict):
            properties = node.get("properties", {})
            for key, child in item.items():
                if key not in properties and node.get("additionalProperties") is False and (child is not None or bool(path)):
                    found.append(([*path, key], child))
                elif key in properties:
                    visit(child, properties[key], [*path, key])
        elif isinstance(item, (list, tuple)) and isinstance(node.get("items"), (dict, bool)):
            for index, child in enumerate(item):
                visit(child, node["items"], [*path, index])

    visit(value, root, [])
    return found


def project_explanations(value, contract):
    """Keep scoped text as explicit metadata; it cannot change execution."""
    payload, annotations, changes = deepcopy(value), [], []
    if not isinstance(value, dict):
        return payload, annotations, changes
    branch = selected_schema(value, contract.output_schema)
    core_review = contract.role == "topic_core_exploration"
    selection = contract.role in {"policy_selection", "output_correction"}
    # A missing/invalid Offer is never repaired by dropping fields.
    if not core_review and (not selection or "offer_id" not in branch.get("properties", {})
                            or "research_task" not in branch.get("properties", {})):
        return payload, annotations, changes
    for path, item in unknown_fields(value, contract.output_schema):
        # These are narrative positions, never alternative verdicts, references
        # or requirements. The original canonical fields must still validate.
        narrative = (len(path) == 1 and path[0] in {
            "rationale", "explanation", "reason_detail", "verdict_reason", "verdict_rationale", "verdict_explanation"
        }) if core_review else is_explanatory_selection_path(path)
        if not narrative or not is_explanatory_selection_value(item):
            continue
        parent = payload
        for part in path[:-1]:
            parent = parent[part]
        scope = ({"role": contract.role, "atom_id": value.get("atom_id")} if core_review
                 else {"offer_id": value["offer_id"]})
        if not core_review and len(path) >= 4 and path[:2] == ["research_task", "comparison"]:
            candidate = value["research_task"]["comparison"][path[2]]
            scope["candidate_ref"] = candidate.get("candidate_ref")
        annotation = {"path": path, "name": path[-1], "value": deepcopy(item), "scope": scope,
                      "interpretation": "explanation_only", "grants_authority": False}
        annotations.append(annotation)
        changes.append({"rule": "scoped_explanatory_annotation", **annotation})
        del parent[path[-1]]
    return payload, annotations, changes


def project_undeclared(value, contract):
    """Retain unknown members as data; only declared members can be consumed."""
    payload, annotations = deepcopy(value), []
    if not isinstance(payload, dict):
        return payload, annotations
    for path, child in unknown_fields(payload, contract.output_schema):
        if path[0] in {*contract.metadata_echoes, 'contract', 'channel'}:
            continue
        parent = payload
        for part in path[:-1]:
            parent = parent[part]
        del parent[path[-1]]
        annotations.append({'path': path, 'value': deepcopy(child), 'grants_authority': False,
                            'interpretation': 'unconsumed_undeclared', 'scope': {'role': contract.role}})
    return payload, annotations


def empty_collections(value, schema):
    """Find collections whose frozen item schema admits no member at all.

    This proves one possible value, [], without choosing evidence or opinions.
    Conditional/union constraints still have to pass whole-output validation.
    """
    root = selected_schema(value, schema)
    found = []

    def visit(item, node, path):
        node = _resolved(node, root)
        if not isinstance(node, dict):
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if key in node.get('properties', {}):
                    visit(child, node['properties'][key], [*path, key])
        elif isinstance(item, list):
            child = _resolved(node.get('items', {}), root)
            forbidden = child is False or isinstance(child, dict) and child.get('enum') == []
            if (item and forbidden and not node.get('prefixItems')
                    and Draft202012Validator({**node, '$defs': root.get('$defs', {})}).is_valid([])):
                found.append((path, deepcopy(item), deepcopy(node)))
            elif isinstance(child, dict):
                for index, element in enumerate(item):
                    visit(element, child, [*path, index])

    visit(value, root, [])
    return found


def project_empty_collections(value, contract):
    payload, annotations = deepcopy(value), []
    for path, items, _ in empty_collections(value, contract.output_schema):
        parent = payload
        for part in path[:-1]:
            parent = parent[part]
        parent[path[-1]] = []
        annotations.append({'path': path, 'value': items, 'grants_authority': False,
                            'interpretation': 'unconsumed_forbidden_members', 'scope': {'role': contract.role}})
    return payload, annotations


def schema_issues(value, contract):
    from .output_contract import _project, _errors
    projected, _, _ = _project(value, contract)
    return _errors(projected, contract), [".".join(map(str, path))
                                         for path, _ in unknown_fields(projected, contract.output_schema)]


def schema_leaf_diagnostics(value, contract):
    """Explain the closest schema branch; never choose a replacement value."""
    def leaves(error):
        if error.validator in {'oneOf', 'anyOf'} and error.context:
            branches = {}
            for child in error.context:
                branches.setdefault(child.schema_path[0], []).extend(leaves(child))
            # A mismatched discriminator is another item type, not a useful
            # correction to this item. Retain exact absolute paths/allowed IDs.
            return min(branches.values(), key=lambda group: (
                sum(e.validator == 'const' for e in group), len(group)))
        return [error]
    errors, _ = schema_issues(value, contract)
    return [{'code': e.validator, 'field_path': list(e.absolute_path),
             'schema_path': list(e.absolute_schema_path), 'actual': e.instance,
             'expected': e.validator_value, 'correctable': True}
            for error in errors for e in leaves(error)]


def correction_diagnostic(error, value, contract):
    """The same result decides admission and supplies compact correction feedback."""
    from .output_contract import OutputIssue, _project
    from ..domain.validation import validation_diagnostics
    from pydantic import ValidationError
    projected, _, _ = _project(value, contract)
    projected, annotations, _ = project_explanations(projected, contract)
    unknown = unknown_fields(projected, contract.output_schema)
    details = getattr(error, "diagnostics", {})
    if isinstance(error, ValidationError):
        details = validation_diagnostics(error)
    while (isinstance(details, dict) and not details.get("failures")
           and isinstance(details.get("original_error"), dict)):
        details = details["original_error"]
    failures = details.get("failures", []) if isinstance(details, dict) else []
    if unknown:
        return {"classification": "schema", "correctable": True,
                "failures": [{"code": "undeclared_non_explanatory_content", "field_path": path,
                              "correctable": True} for path, _ in unknown],
                "next_action": "retain_undeclared_fields", "explanatory_annotations": annotations}
    if any(f.get("correctable") is False for f in failures) or details.get("correctable") is False:
        return {**details, "correctable": False, "next_action": "inspect_contract"}
    branch = selected_schema(projected, contract.output_schema)
    errors = list(Draft202012Validator(branch).iter_errors(projected))
    compact = [{"code": e.validator, "field_path": list(e.path), "expected": str(e.validator_value)
                if e.validator in {"type", "minItems", "minLength"} else e.validator,
                "correctable": True} for e in errors]
    allowed_error = (isinstance(error, (OutputIssue, ValidationError)) or
                     getattr(error, "code", None) == "invalid_policy_selection" or
                     details.get("correctable") is True)
    correctable = bool(contract.correction_policy and allowed_error and
                       (errors or failures or details.get("correctable") is True))
    return {"classification": "task_contract" if failures else "schema", "correctable": correctable,
            "failures": failures or compact, "explanatory_annotations": annotations,
            "next_action": "correct_original_output" if correctable else "replay_or_inspect_contract"}
