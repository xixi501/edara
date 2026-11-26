"""Schema-directed completion using the existing immutable correction slots.

Only failing fields are requested. In particular, an independent reviewer never
receives the earlier report's valid judgments or prose. The original response,
including unconsumed fields, stays in the raw ledger.
"""
from __future__ import annotations

import json
from copy import deepcopy

from ..domain.contracts import FrameworkError
from .output_contract import OutputContract, OutputIssue, _errors, _project, strict_equal
from .output_diagnostics import unknown_fields, selected_schema, _resolved, empty_collections
from .read_scope import memoized_read
from .store import canonical, digest, row, rows, has_table

LEGACY_PROTOCOL = 'output-correction/v8'
CONTEXT_PROTOCOL = 'output-correction/v9'
PROTOCOL = 'output-correction/v10'
EMPTY_REVIEW_PROTOCOL = 'output-correction/v11'
PROSE_ADAPTATION_PROTOCOL = 'output-correction/v12'
COMPACT_PROTOCOL = 'output-correction/v13'
CONSTRAINT_PROTOCOL = 'output-correction/v14'
PROSE_ADAPTATION_POLICY = 'prose-format-adaptation/v1'
PROTOCOLS = {
    LEGACY_PROTOCOL, CONTEXT_PROTOCOL, PROTOCOL, EMPTY_REVIEW_PROTOCOL,
    PROSE_ADAPTATION_PROTOCOL, COMPACT_PROTOCOL, CONSTRAINT_PROTOCOL,
}
NULL_RETENTION = 'schema-null-retention-recovery/v1'
SYSTEM = '''Repair only the listed invalid or missing output fields using the original task and supplied materials.
Return exactly the requested repairs matching output_schema. Existing valid fields and judgments are retained by the system.
Do not repeat the prior report, change valid scientific judgments, invent evidence, or treat formatting as scientific acceptance.
For a missing scientific check, independently assess only that check using the original materials. Negative findings are valid.
An undeclared field may be removed from the executable object; its original content remains permanently recorded.'''
CONTEXT_SYSTEM = SYSTEM + '''
The system has already applied verified representation mappings. Repair every listed field exactly once.
field_context contains the invalid value and, where safe, locked context from that same incomplete record.
It is context for interpreting the field, not permission to rewrite other fields or scientific judgments.
Preserve the meaning of obligations; do not move their deadlines merely to obtain an accepted report.'''
PROSE_ADAPTATION_SYSTEM = '''Your previous response completed the scientific task in an unaccepted structure (plain text/Markdown or non-contract JSON keys) instead of the required output_schema.
Faithfully transcribe ONLY the scientific judgments, objections, required_changes, and cited evidence IDs already present in unstructured_source into the exact repairs matching output_schema.
STRICT INTEGRITY RULES:
1. Do NOT soften, drop, or convert any negative/partial/insufficient/misaligned objection in unstructured_source into pass.
2. Any required criterion NOT explicitly evaluated as passing in unstructured_source must NOT be fabricated as pass; mark it conservatively (partial or insufficient) citing the unresolved gap.
3. Use only evidence IDs and packet field pointers present in original_request; do not invent references or evidence.
4. Return strictly one valid raw JSON object matching output_schema (starting with '{' and ending with '}'), with no Markdown headings or code fences.
5. Each object in repairs must include 'field', 'operation', and 'value' matching output_schema (do not echo 'path' or invent extra keys).'''


def validate_adaptation_config(config):
    policy = config.get('output_adaptation_policy')
    if policy is not None and policy != PROSE_ADAPTATION_POLICY:
        raise FrameworkError('execution_config_invalid', 'Unknown frozen output adaptation policy')


def prose_adaptation_enabled(conn, operation):
    if not operation or not has_table(conn, 'execution_state'):
        return False
    saved = row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (operation['execution_id'],))
    if not saved:
        return False
    config = json.loads(saved['config_json'] or '{}')
    return config.get('output_adaptation_policy') == PROSE_ADAPTATION_POLICY


def system_for(protocol):
    if protocol == PROSE_ADAPTATION_PROTOCOL:
        return PROSE_ADAPTATION_SYSTEM
    return SYSTEM if protocol == LEGACY_PROTOCOL else CONTEXT_SYSTEM


def normalized(previous, contract, request, *, protocol=PROTOCOL):
    from .output_projection import projection_candidate
    projected = projection_candidate(previous, contract, request, field_aliases=protocol != CONTEXT_PROTOCOL,
                                     routing_aliases=False)  # Existing request protocols predate routing alias projection.
    value = projected['payload'] if projected else previous
    payload, _, changes = _project(value, contract)
    return payload, [*(projected['changes'] if projected else []), *changes]


def _field_context(previous, specs):
    """Only a failed field's own record; never expose a valid reviewer finding."""
    context = []
    for spec in specs:
        path = spec['path']
        item = {'field': spec['field']}
        try:
            value = _get(previous, path)
            if isinstance(value, dict) or isinstance(value, list) and any(isinstance(v, (dict, list)) for v in value):
                item['invalid_value_type'] = type(value).__name__
            else:
                item['invalid_value'] = deepcopy(value)
        except (KeyError, IndexError, TypeError):
            item['missing'] = True
        if path:
            parent = _get(previous, path[:-1])
            if isinstance(parent, dict) and not {'verdict', 'decision', 'reason', 'required_changes'} & set(parent):
                # Immediate siblings only. Do not copy unrelated nested reports.
                unlocked = {s['path'][-1] for s in specs if s['path'] and s['path'][:-1] == path[:-1]}
                siblings = {key: deepcopy(value) for key, value in parent.items()
                    if key not in unlocked and isinstance(value, (str, int, float, bool))}
                if siblings:
                    item['locked_context'] = siblings
        context.append(item)
    return context


def _pointer(path):
    return '/' + '/'.join(str(x).replace('~', '~0').replace('/', '~1') for x in path)


def _get(value, path):
    for part in path:
        value = value[part]
    return value


def _thaw(node):
    return json.loads(json.dumps(node))


def _node(schema, path):
    root = schema
    for part in path:
        schema = _resolved(schema, root)
        schema = schema.get('items', {}) if isinstance(part, int) else schema.get('properties', {}).get(part, {})
    return _thaw(_resolved(schema, root))


def _invalid_paths(errors):
    paths = set()
    for error in errors:
        if error.validator in {'additionalProperties', 'unevaluatedProperties'}:
            continue
        base = tuple(error.absolute_path)
        if error.validator == 'required' and isinstance(error.instance, dict):
            for key in error.validator_value:
                if key not in error.instance:
                    paths.add((*base, key))
        else:
            paths.add(base)
    return paths


def _if_defined(if_schema, value, cur_path, root, invalid_paths):
    """True iff every property tested by `if_schema` is present and valid in `value`."""
    node = _resolved(if_schema, root)
    if not isinstance(node, dict):
        return False
    props = node.get('properties')
    if props:
        if not isinstance(value, dict):
            return False
        for key, sub in props.items():
            if key not in value:
                return False
            if not _if_defined(sub, value[key], (*cur_path, key), root, invalid_paths):
                return False
    else:
        if any(cur_path[:len(inv)] == inv or inv[:len(cur_path)] == cur_path for inv in invalid_paths):
            return False
    for req in node.get('required', ()):
        if not isinstance(value, dict) or req not in value:
            return False
        if not props or req not in props:
            req_path = (*cur_path, req)
            if any(req_path[:len(inv)] == inv or inv[:len(req_path)] == req_path for inv in invalid_paths):
                return False
    return True


def _merge_schema_constraints(base, extra, root, *, _defs=None):
    """Narrow `base` by an active conditional or `contains` constraint `extra`."""
    from jsonschema import Draft202012Validator
    if extra is True or (isinstance(extra, dict) and not extra):
        return _thaw(base)
    if extra is False or base is False:
        return False
    if strict_equal(base, extra):
        return _thaw(base)
    base_r = _resolved(base, root)
    extra_r = _resolved(extra, root)
    if extra_r is True or (isinstance(extra_r, dict) and not extra_r):
        return _thaw(base)
    if extra_r is False or base_r is False:
        return False
    if strict_equal(base_r, extra_r):
        return _thaw(base)
    if not isinstance(base_r, dict) or not isinstance(extra_r, dict):
        return _thaw(extra_r)
    defs = _defs if _defs is not None else (_thaw(root.get('$defs', {})) if isinstance(root, dict) else {})
    if 'const' in extra_r:
        val = extra_r['const']
        ok = (Draft202012Validator({**_thaw(base_r), '$defs': defs}).is_valid(val)
              and Draft202012Validator({**_thaw(extra_r), '$defs': defs}).is_valid(val))
        return {'const': _thaw(val)} if ok else False
    if 'const' in base_r:
        val = base_r['const']
        ok = Draft202012Validator({**_thaw(extra_r), '$defs': defs}).is_valid(val)
        return {'const': _thaw(val)} if ok else False
    if 'enum' in extra_r:
        base_validator = Draft202012Validator({**_thaw(base_r), '$defs': defs})
        extra_validator = Draft202012Validator({**_thaw(extra_r), '$defs': defs})
        allowed = [_thaw(v) for v in extra_r['enum']
                   if base_validator.is_valid(v) and extra_validator.is_valid(v)]
        return {'enum': allowed} if allowed else False
    if 'enum' in base_r and any(k in extra_r for k in (
            'type', 'pattern', 'minLength', 'maxLength', 'minimum', 'maximum', 'anyOf', 'oneOf', 'not')):
        extra_validator = Draft202012Validator({**_thaw(extra_r), '$defs': defs})
        allowed = [_thaw(v) for v in base_r['enum'] if extra_validator.is_valid(v)]
        return {'enum': allowed} if allowed else False
    if extra_r.get('type') == 'null' and set(extra_r) == {'type'}:
        ok = Draft202012Validator({**_thaw(base_r), '$defs': defs}).is_valid(None)
        return {'type': 'null'} if ok else False
    merged = _thaw(base_r)
    if 'type' in extra_r:
        e_types = [extra_r['type']] if isinstance(extra_r['type'], str) else list(extra_r['type'])
        if 'type' in merged:
            b_types = [merged['type']] if isinstance(merged['type'], str) else list(merged['type'])
            common = [t for t in b_types if t in e_types]
            if not common:
                return False
            merged['type'] = common[0] if len(common) == 1 else common
        else:
            if 'anyOf' in merged and all(t != 'object' for t in e_types):
                kept = [b for b in merged['anyOf']
                        if isinstance(_resolved(b, root), dict) and _resolved(b, root).get('type') in (None, *e_types)]
                if len(kept) == 1:
                    return _merge_schema_constraints(kept[0], extra_r, root, _defs=defs)
            merged['type'] = extra_r['type'] if isinstance(extra_r['type'], str) else list(e_types)
    if 'properties' in extra_r:
        props = merged.setdefault('properties', {})
        for key, sub_extra in extra_r['properties'].items():
            if key in props:
                props[key] = _merge_schema_constraints(props[key], sub_extra, root, _defs=defs)
            else:
                props[key] = _thaw(sub_extra)
    if 'required' in extra_r:
        merged['required'] = list(dict.fromkeys([*merged.get('required', ()), *extra_r['required']]))
    if 'items' in extra_r:
        merged['items'] = (_merge_schema_constraints(merged['items'], extra_r['items'], root, _defs=defs)
                           if 'items' in merged else _thaw(extra_r['items']))
    if 'contains' in extra_r:
        if 'contains' not in merged:
            merged['contains'] = _thaw(extra_r['contains'])
        elif not strict_equal(merged['contains'], extra_r['contains']):
            merged.setdefault('allOf', []).append({'contains': _thaw(extra_r['contains'])})
    for key in ('minItems', 'minLength', 'minimum', 'exclusiveMinimum', 'minProperties'):
        if key in extra_r:
            merged[key] = max(merged[key], extra_r[key]) if key in merged else extra_r[key]
    for key in ('maxItems', 'maxLength', 'maximum', 'exclusiveMaximum', 'maxProperties'):
        if key in extra_r:
            merged[key] = min(merged[key], extra_r[key]) if key in merged else extra_r[key]
    if extra_r.get('additionalProperties') is False:
        merged['additionalProperties'] = False
    if extra_r.get('uniqueItems') is True:
        merged['uniqueItems'] = True
    for key in ('pattern', 'format'):
        if key in extra_r and key not in merged:
            merged[key] = extra_r[key]
    return merged


def _apply_active_conditionals(node, cur_val, cur_path, root, invalid_paths, *, _defs=None):
    from jsonschema import Draft202012Validator
    if not isinstance(node, dict):
        return node
    branches = []
    if 'if' in node:
        branches.append(node)
    for item in node.get('allOf', ()):
        resolved = _resolved(item, root)
        if isinstance(resolved, dict):
            branches.append(resolved)
    if not branches:
        return node
    defs = _defs if _defs is not None else (_thaw(root.get('$defs', {})) if isinstance(root, dict) else {})
    merged = _thaw(node)
    for branch in branches:
        if 'if' not in branch:
            # Skip standalone array `contains` constraints here; each failing
            # `contains` is handled individually as an append repair slot.
            if set(branch) == {'contains'}:
                continue
            merged = _merge_schema_constraints(merged, branch, root, _defs=defs)
            continue
        if not _if_defined(branch['if'], cur_val, cur_path, root, invalid_paths):
            continue
        matched = Draft202012Validator({**_thaw(branch['if']), '$defs': defs}).is_valid(cur_val)
        chosen = branch.get('then') if matched else branch.get('else')
        if chosen is not None:
            chosen = _apply_active_conditionals(
                _resolved(chosen, root), cur_val, cur_path, root, invalid_paths, _defs=defs)
            merged = _merge_schema_constraints(merged, chosen, root, _defs=defs)
    return merged


def _effective_node(schema, value, path, *, invalid_paths=()):
    root = schema
    cur_schema = _resolved(schema, root)
    cur_val = value
    has_val = True
    cur_path = ()
    for part in path:
        if has_val and isinstance(cur_schema, dict):
            cur_schema = _apply_active_conditionals(cur_schema, cur_val, cur_path, root, invalid_paths)
        if not isinstance(cur_schema, dict):
            cur_schema = {}
            break
        if isinstance(part, int):
            cur_schema = cur_schema.get('items', {})
        else:
            props = cur_schema.get('properties', {})
            if part in props:
                cur_schema = props[part]
            elif isinstance(cur_schema.get('additionalProperties'), dict):
                cur_schema = cur_schema['additionalProperties']
            else:
                cur_schema = {}
        cur_schema = _resolved(cur_schema, root)
        cur_path = (*cur_path, part)
        if has_val:
            try:
                cur_val = cur_val[part]
            except (KeyError, IndexError, TypeError):
                has_val = False
    if has_val and isinstance(cur_schema, dict):
        cur_schema = _apply_active_conditionals(cur_schema, cur_val, cur_path, root, invalid_paths)
    return _thaw(_resolved(cur_schema, root))


def _choose_protocol(previous, contract, *, collection_repair=True):
    base_specs = specification(previous, contract, collection_repair=collection_repair)
    narrow_specs = specification(previous, contract, collection_repair=collection_repair, narrow_constraints=True)
    if not strict_equal(narrow_specs, base_specs):
        return CONSTRAINT_PROTOCOL, narrow_specs
    if _compact_schema_savings(base_specs) >= 4096:
        return COMPACT_PROTOCOL, base_specs
    return PROTOCOL, base_specs


def specification(value, contract, *, collection_repair=True, narrow_constraints=False):
    schema = selected_schema(value, contract.output_schema)
    unknown = unknown_fields(value, schema)
    specs = {tuple(path): {'path': list(path), 'operation': 'remove'} for path, _ in unknown}
    errors = list(_errors(value, contract))
    invalid = _invalid_paths(errors) if narrow_constraints else ()

    def node_for(path):
        return _effective_node(schema, value, path, invalid_paths=invalid) if narrow_constraints else deepcopy(_node(schema, path))

    completions = {}
    for error in errors:
        if error.validator == 'contains' and isinstance(error.instance, list):
            path = tuple(error.absolute_path)
            if narrow_constraints:
                base_item = node_for([*path, len(error.instance)])
                node = _merge_schema_constraints(base_item, error.validator_value, schema)
            else:
                node = deepcopy(_node(schema, [*path, 0]))
                if isinstance(error.validator_value, dict):
                    for key, field in error.validator_value.get('properties', {}).items():
                        node.setdefault('properties', {})[key] = deepcopy(field)
            completions.setdefault(path, []).append(node)
    for error in errors:
        path = tuple(error.absolute_path)
        if error.validator == 'minItems' and isinstance(error.instance, list) and path not in completions:
            item_node = node_for([*path, len(error.instance)]) if narrow_constraints else _node(schema, [*path, 0])
            completions[path] = [deepcopy(item_node)
                                 for _ in range(error.validator_value - len(error.instance))]
    for path, nodes in completions.items():
        start = len(_get(value, path))
        for index, node in enumerate(nodes, start):
            specs[(*path, index)] = {'path': [*path, index], 'operation': 'set', 'schema': node}
    for error in errors:
        path = list(error.absolute_path)
        if tuple(path) in completions and error.validator in {'contains', 'minItems'}:
            continue
        if error.validator in {'additionalProperties', 'unevaluatedProperties'}:
            continue
        if error.validator == 'required' and isinstance(error.instance, dict):
            for key in error.validator_value:
                if key not in error.instance:
                    p = [*path, key]
                    specs[tuple(p)] = {'path': p, 'operation': 'set', 'schema': node_for(p)}
        else:
            specs[tuple(path)] = {'path': path, 'operation': 'set', 'schema': node_for(path)}
    if collection_repair:
        for path, _, node in empty_collections(value, schema):
            specs[tuple(path)] = {'path': path, 'operation': 'set', 'schema': node}
    # A parent repair owns its subtree; never apply a stale child array index.
    paths = sorted(specs, key=lambda p: (len(p), repr(p)))
    selected = []
    for path in paths:
        if not any(path[:len(parent)] == parent for parent in selected):
            selected.append(path)
    return [dict(specs[path], field=_pointer(path)) for path in selected]


def _compact_schema_savings(specs):
    counts, sizes = {}, {}
    for item in specs:
        if item.get('operation') == 'set' and isinstance(item.get('schema'), dict) and '$ref' not in item['schema']:
            raw = canonical(item['schema'])
            if len(raw) >= 256:
                key = digest(item['schema'])[:12]
                counts[key] = counts.get(key, 0) + 1
                sizes[key] = len(raw)
    return sum((count - 1) * sizes[key] for key, count in counts.items() if count >= 2)


def _hoist_shared_schemas(specs, base_defs):
    counts, schemas = {}, {}
    for item in specs:
        if item.get('operation') == 'set' and isinstance(item.get('schema'), dict) and '$ref' not in item['schema']:
            raw = canonical(item['schema'])
            if len(raw) >= 256:
                key = digest(item['schema'])[:12]
                counts[key] = counts.get(key, 0) + 1
                schemas.setdefault(key, item['schema'])
    defs = json.loads(canonical(base_defs or {}))
    refs = {}
    for key in sorted(k for k, count in counts.items() if count >= 2):
        name = f'repair_value_{key}'
        while name in defs and not strict_equal(defs[name], schemas[key]):
            name += '_'
        defs[name] = deepcopy(schemas[key])
        refs[key] = {'$ref': f'#/$defs/{name}'}
    compact_specs = []
    for item in specs:
        if item.get('operation') == 'set' and isinstance(item.get('schema'), dict) and '$ref' not in item['schema']:
            key = digest(item['schema'])[:12]
            if key in refs:
                compact_specs.append({**item, 'schema': deepcopy(refs[key])})
                continue
        compact_specs.append(deepcopy(item))
    return compact_specs, defs


def repair_schema(specs, contract, *, allow_path_echo=False, defs=None):
    choices = []
    for item in specs:
        props = {'field': {'const': item['field']}, 'operation': {'const': item['operation']}}
        required = ['field', 'operation']
        if item['operation'] == 'set':
            props['value'] = item['schema']
            required.append('value')
        if allow_path_echo and 'path' in item:
            props['path'] = {'const': item['path']}
        choices.append({'type': 'object', 'properties': props, 'required': required, 'additionalProperties': False})
    return {'type': 'object', 'properties': {'repairs': {'type': 'array', 'minItems': len(specs),
        'maxItems': len(specs), 'items': {'oneOf': choices}}}, 'required': ['repairs'],
        'additionalProperties': False, '$defs': deepcopy(contract.output_schema.get('$defs', {}) if defs is None else defs)}


def _judgments(value, schema, path=(), root=None, *, unfilled=()):
    """Valid existing decisions cannot be discarded by replacing an ancestor."""
    from jsonschema import Draft202012Validator
    root = schema if root is None else root
    schema = _resolved(schema, root)
    result = {}
    if isinstance(value, dict) and isinstance(schema, dict):
        for key, child in value.items():
            node = schema.get('properties', {}).get(key)
            if node is None:
                continue
            rule = {**node, '$defs': root.get('$defs', {})} if isinstance(node, dict) else node
            child_path = (*path, key)
            if (not any(p[:len(child_path)] == child_path for p in unfilled)
                    and Draft202012Validator(rule).is_valid(child)):
                result[(*path, key)] = child
            result.update(_judgments(child, node, child_path, root, unfilled=unfilled))
    elif isinstance(value, list) and isinstance(schema, dict) and isinstance(schema.get('items'), dict):
        for index, child in enumerate(value):
            result.update(_judgments(child, schema['items'], (*path, index), root, unfilled=unfilled))
    return result


def _unfilled(original, specs, contract):
    # A base property (e.g. a nullable field required by a conditional, a conditional
    # const/enum like stage_adequate->null or applicability->current, or an array
    # failing conditional `contains`/`minItems`) can pass its isolated base property
    # schema yet fail the enclosing conditional contract. Unlock ONLY the exact path
    # proven invalid by _errors(original, contract) that `specs` explicitly targets
    # (for `contains`/`minItems`, ONLY append specs beyond the existing list length);
    # every valid sibling judgment and existing list element stays locked.
    unlocked = set()
    for error in _errors(original, contract):
        if not error.absolute_path:
            continue
        path = list(error.absolute_path)
        if error.validator in {'contains', 'minItems'} and isinstance(error.instance, list):
            if any(s['operation'] == 'set'
                   and len(s['path']) == len(path) + 1
                   and s['path'][:-1] == path
                   and isinstance(s['path'][-1], int)
                   and s['path'][-1] >= len(error.instance)
                   for s in specs):
                unlocked.add(tuple(path))
        elif error.validator in {'const', 'enum', 'type', 'anyOf', 'oneOf'}:
            if any(s['operation'] == 'set' and path[:len(s['path'])] == s['path'] for s in specs):
                unlocked.add(tuple(path))
    return unlocked


def apply_fields(original, patches, specs, contract, *, complete_nulls=True):
    expected = {s['field']: s for s in specs}
    repairs = patches.get('repairs', [])
    if len(repairs) != len(expected) or {p.get('field') for p in repairs} != set(expected):
        raise OutputIssue('Each failed field needs exactly one repair')
    result = deepcopy(original)
    # Delete array positions from the end; ordinary removals are object extras.
    def order(patch):
        remove = patch.get('operation') == 'remove'
        return (0 if remove else 1, tuple((0, part) if isinstance(part, str) else
                (1, -part if remove else part) for part in expected[patch['field']]['path']))
    for patch in sorted(repairs, key=order):
        spec = expected[patch['field']]
        if patch.get('operation') != spec['operation']:
            raise OutputIssue('Repair changed its allowed field operation')
        path = spec['path']
        if not path:
            result = deepcopy(patch['value'])
        else:
            parent = _get(result, path[:-1])
            if spec['operation'] == 'remove':
                del parent[path[-1]]
            else:
                if isinstance(parent, list) and path[-1] == len(parent):
                    parent.append(deepcopy(patch['value']))
                else:
                    parent[path[-1]] = deepcopy(patch['value'])
    author = contract.role.startswith('policy_author_') or contract.role in {'topic_core_draft', 'topic_core_sources_draft'}
    unfilled = _unfilled(original, specs, contract) if complete_nulls else ()
    retained = {} if author else _judgments(original, selected_schema(original, contract.output_schema), unfilled=unfilled)
    for path, prior in retained.items():
        try:
            current = _get(result, path)
        except (KeyError, IndexError, TypeError):
            current = object()
        if not strict_equal(prior, current):
            raise OutputIssue('Structural recovery cannot replace a valid scientific judgment', classification='scientific_revision')
    return result


def eligible(contract):
    if contract.role == 'output_correction' or contract.correction_policy:
        return False
    from .output_catalog import _MODELS, _AUTHORS
    return (contract.role in _MODELS or contract.role.startswith('topic_') or
            contract.role in {'research_reviewer', 'research_arbiter', 'policy_audit'} or
            contract.role in {'policy_author_' + kind for kind in _AUTHORS})


def _empty_final(conn, operation):
    """Prove absence of final content; never interpret a reasoning field."""
    from .operations import OperationService
    try:
        captured = OperationService(conn).captured_empty_response(operation['operation_id'])
    except FrameworkError:
        return None
    failed = operation.get('original_processing')
    if (operation['request'].get('response_mode') == 'text/v1'
            or captured['finish_reason'] not in {'stop', '', None} or captured['billing_status'] != 'settled'
            or captured['content'].strip() or not failed or failed['status'] != 'invalid'
            or failed['raw_id'] != captured['raw_id']
            or failed['error_code'] not in {'invalid_model_output', 'model_json_shape'}):
        return None
    return captured


def empty_review_proof(conn, operation_id):
    """An empty Review has missing checks, not an accepted empty JSON object."""
    from .operations import OperationService
    operation = OperationService(conn).get(operation_id)
    if not operation or not operation['request'].get('output_contract'):
        return None
    contract = OutputContract.model_validate(operation['request']['output_contract'])
    if contract.role not in {'research_reviewer', 'research_arbiter'} or not eligible(contract):
        return None
    captured = _empty_final(conn, operation)
    if captured is None:
        return None
    return {**{k: v for k, v in captured.items() if k not in {'content', 'finish_reason'}},
        'result': {}, 'missing_final_content': {'protocol': 'empty-final-review/v1',
            'content_sha256': digest(captured['content']),
            'original_failure_id': operation['original_processing']['processing_id']}}


def prose_adaptation_proof(conn, operation_id):
    """Prove a settled non-JSON prose or custom-schema JSON response eligible for faithful transcription."""
    from .operations import OperationService
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation or not operation['request'].get('output_contract'):
        return None
    if not prose_adaptation_enabled(conn, operation):
        return None
    contract = OutputContract.model_validate(operation['request']['output_contract'])
    if not eligible(contract):
        return None
    try:
        captured = operations.captured_response(operation_id)
    except FrameworkError:
        return None
    if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
        return None
    # Case A: settled non-empty plain text / Markdown with no valid JSON structure.
    try:
        saved = operations.saved_result(operation_id)
    except FrameworkError:
        failed = operation.get('original_processing')
        content = captured.get('content') or ''
        if (not content.strip() or not failed or failed['status'] != 'invalid'
                or failed['raw_id'] != captured['raw_id']
                or failed['error_code'] not in {'model_json_shape', 'invalid_model_output'}):
            return None
        return {
            **{k: v for k, v in captured.items() if k not in {'content', 'finish_reason'}},
            'result': {},
            'unstructured_source': {
                'protocol': PROSE_ADAPTATION_POLICY,
                'format': 'markdown_or_text',
                'content': content,
                'content_sha256': digest(content),
                'original_failure_id': failed['processing_id'],
            },
        }
    # Case B: settled valid JSON object that invented custom top-level keys and omitted all required keys.
    raw_obj = saved.get('result')
    if not isinstance(raw_obj, dict):
        return None
    schema = selected_schema(raw_obj, contract.output_schema)
    required = list(schema.get('required') or ())
    if not required or any(key in raw_obj for key in required):
        return None
    top_unknown = [
        (path, val) for path, val in unknown_fields(raw_obj, contract.output_schema)
        if len(path) == 1 and val not in (None, '', [], {})
    ]
    if not top_unknown:
        return None
    content = canonical(raw_obj)
    return {
        **saved,
        'result': {},
        'unstructured_source': {
            'protocol': PROSE_ADAPTATION_POLICY,
            'format': 'custom_json',
            'content': content,
            'content_sha256': digest(raw_obj),
            'original_processing_id': saved['processing_id'],
        },
    }


def _adaptation_profile(origin, capacity=None):
    from .correction import _completion_profile
    from ..domain.live import ModelProfile
    base = _completion_profile(origin, capacity).model_dump(mode='json')
    params = dict(base.get('parameters') or {})
    if params.get('temperature') is not None and params['temperature'] > 0.1:
        params['temperature'] = 0.1
    if base.get('capacity_policy') is None and params.get('max_tokens') is not None:
        params['max_tokens'] = min(int(params['max_tokens']), 24576)
    base['parameters'] = params
    return ModelProfile.model_validate(base)


def _origin(conn, operation_id, *, preview=False):
    from .operations import OperationService
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    contract = OutputContract.model_validate(operation['request']['output_contract'])
    if not eligible(contract):
        raise OutputIssue('This role uses its existing bounded correction policy')
    missing = empty_review_proof(conn, operation_id)
    if missing:
        return operation, contract, missing, {}
    adapted = prose_adaptation_proof(conn, operation_id)
    if adapted:
        return operation, contract, adapted, {}
    captured = operations.captured_response(operation_id)
    if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
        raise OutputIssue('Schema completion requires a complete settled response')
    try:
        proof = operations.saved_result(operation_id)
    except FrameworkError as error:
        if not preview or error.code != 'operation_not_processed':
            raise
        # A historical syntax failure can now have a local interpretation plus
        # remaining field defects. Advertise that chain without writing a proof;
        # the original consumer must persist it before any model correction.
        proof = operations.preview_json_recovery(operation_id)
    return operation, contract, proof, _project(proof['result'], contract)[0]


def repair_material(origin, contract, proof, previous, number, *, collection_repair=True, capacity=None,
                    protocol=PROTOCOL):
    missing = proof.get('missing_final_content')
    unstructured = proof.get('unstructured_source')
    if bool(missing) != (protocol == EMPTY_REVIEW_PROTOCOL):
        raise OutputIssue('Missing final Review content requires its distinct completion protocol')
    if bool(unstructured) != (protocol == PROSE_ADAPTATION_PROTOCOL):
        raise OutputIssue('Unstructured format adaptation requires its distinct transcription protocol')
    projection = []
    if protocol != LEGACY_PROTOCOL:
        previous, _ = normalized(previous, contract, origin['request'], protocol=protocol)
        _, projection = normalized(proof['result'], contract, origin['request'], protocol=protocol)
    specs = specification(
        previous, contract,
        collection_repair=collection_repair,
        narrow_constraints=(protocol == CONSTRAINT_PROTOCOL),
    )
    defs = None
    if protocol == COMPACT_PROTOCOL or (protocol == CONSTRAINT_PROTOCOL and _compact_schema_savings(specs) >= 4096):
        specs, defs = _hoist_shared_schemas(specs, contract.output_schema.get('$defs', {}))
    return {'protocol': protocol, 'mode': 'schema_repair', 'origin_operation_id': origin['operation_id'],
        **({'collection_repair': 'empty-collections/v1'} if collection_repair and
           empty_collections(previous, contract.output_schema) else {}),
        'correction_number': number, 'source_raw_id': proof['raw_id'],
        'original_output_sha256': digest(proof['result']), 'previous_output_sha256': digest(previous),
        **({'missing_final_content': missing} if missing else {}),
        **({'unstructured_source': unstructured} if unstructured else {}),
        'original_request': {k: origin['request'][k] for k in ('system', 'user')},
        'repair_specification': specs,
        'output_schema': repair_schema(specs, contract, allow_path_echo=protocol == PROSE_ADAPTATION_PROTOCOL, defs=defs),
        **({'field_context': _field_context(previous, specs), 'projection': projection} if protocol != LEGACY_PROTOCOL else {}),
        **({'capacity_recovery': capacity} if capacity else {})}


@memoized_read
def slot_limit(conn, operation):
    """A single bounded continuation for proved projection loss in legacy slots.

    Both old failures, children, requests and partial results are verified first.
    The new protocol has at most two additional slots, never a refreshed counter.
    """
    from .correction import _slot_operations
    from .operations import OperationService
    from .service import RuntimeService
    if not has_table(conn, 'execution_processing') or not operation.get('request', {}).get('output_contract'):
        return 2
    contract = OutputContract.model_validate(operation['request']['output_contract'])
    if not eligible(contract):
        return 2
    facts = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version IN "
        "('output-correction/v1:1','output-correction/v1:2') ORDER BY processor_version", (operation['operation_id'],))
    if len(facts) != 2 or any(f['status'] != 'invalid' or
            json.loads(f['result_json'] or '{}').get('protocol') != LEGACY_PROTOCOL for f in facts):
        return 2
    origin, contract, proof, previous = _origin(conn, operation['operation_id'])
    ops = OperationService(conn)
    for number, saved in enumerate(facts, 1):
        fact = json.loads(saved['result_json'])
        child = ops.get(fact['correction_operation_id'])
        material = json.loads(child['request']['user'])
        expected = repair_material(origin, contract, proof, previous, number,
            collection_repair=material.get('collection_repair') == 'empty-collections/v1',
            capacity=_capacity(conn, origin, number), protocol=LEGACY_PROTOCOL)
        child_contract = OutputContract(role='output_correction', schema=expected['output_schema'],
                                        semantic_validator='schema-fields/v1')
        slot = RuntimeService(conn)._command(f"output-correction:{origin['operation_id']}:{number}", {
            'origin_operation_id': origin['operation_id'], 'request_hash': origin['request_hash'],
            'raw_hash': origin['raw']['raw_hash'], 'material': material})
        if (material != expected or child['request']['system'] != SYSTEM or not slot or
                child['request']['output_contract'] != child_contract.model_dump(mode='json', by_alias=True) or
                saved['processing_id'] != 'process-' + digest([origin['operation_id'], proof['raw_id'],
                    f'output-correction/v1:{number}'])[:32] or
                _slot_operations(conn, slot['job_id']) != [{'operation_id': child['operation_id']}] or
                saved['raw_id'] != proof['raw_id'] or fact['before'] != previous or fact['number'] != number):
            raise FrameworkError('output_correction_receipt_conflict', 'Legacy projection recovery lost its frozen binding')
        from ..domain.live import ModelProfile
        validate_profile(conn, child['request'], ModelProfile.model_validate(child['profile']))
        candidate = failed_candidate(conn, child, previous, contract, material)
        if not strict_equal(candidate, fact['candidate']):
            raise FrameworkError('output_correction_receipt_conflict', 'Legacy partial repair differs from captured bytes')
        previous = candidate
    candidate, changes = normalized(previous, contract, origin['request'])
    before = {s['field'] for s in specification(previous, contract)}
    after = {s['field'] for s in specification(candidate, contract)}
    return 4 if changes and after and after < before else 2


def _capacity(conn, origin, number):
    """Only an exact prior rejection can reduce the next original slot's cap."""
    if number < 2:
        return None
    from .correction import captured_capacity_failure, COMPLETION_CAPACITY_PROTOCOL
    from .operations import OperationService
    prior = row(conn, 'SELECT result_json FROM execution_processing WHERE operation_id=? AND processor_version=?',
                (origin['operation_id'], f'output-correction/v1:{number-1}'))
    fact = json.loads(prior['result_json']) if prior else {}
    if not fact.get('capacity_failure'):
        return None
    child = OperationService(conn).get(fact['correction_operation_id'])
    failure = captured_capacity_failure(conn, child)
    if not failure or failure != fact['capacity_failure'] or failure['output_limit'] < 2:
        raise FrameworkError('output_correction_unbound', 'Capacity recovery needs its exact reducible rejection')
    return {'rejection': failure, 'capacity': {'protocol': COMPLETION_CAPACITY_PROTOCOL,
        'origin_profile_sha256': digest(origin['profile']), 'max_output_tokens': failure['output_limit'] // 2}}


def validate_profile(conn, request, profile):
    material = json.loads(request['user'])
    if material.get('protocol') not in PROTOCOLS:
        return
    from .operations import OperationService
    from .correction import _completion_profile
    origin = OperationService(conn).get(material['origin_operation_id'])
    authority = _capacity(conn, origin, material['correction_number'])
    expected = (_adaptation_profile(origin, authority['capacity'] if authority else None)
                if material.get('protocol') == PROSE_ADAPTATION_PROTOCOL
                else _completion_profile(origin, authority['capacity'] if authority else None))
    if profile.model_dump(mode='json') != expected.model_dump(mode='json'):
        raise FrameworkError('output_correction_unbound', 'A repair must keep its exact original or reduced child profile')
    return origin['profile'] if (authority or material.get('protocol') == PROSE_ADAPTATION_PROTOCOL) else None


def _null_retention_basis(conn, operation_id):
    """Reuse the earliest paid patch misrejected by the old null lock.

    This is a new interpretation, not a replacement of the failed slot. Later
    attempts remain recorded and charged; they are not selected by their score.
    """
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? "
                "AND processor_version='output-correction/v1:1'", (operation_id,))
    if not saved or saved['status'] != 'invalid':
        return None
    fact = json.loads(saved['result_json'] or '{}')
    if (fact.get('protocol') not in PROTOCOLS or
            fact.get('diagnostics', {}).get('classification') != 'scientific_revision'):
        return None
    from .operations import OperationService
    from .output import processed_receipt
    from .output_contract import decode_output
    from ..domain.live import ModelProfile
    origin, contract, proof, previous = _origin(conn, operation_id)
    child = OperationService(conn).get(fact['correction_operation_id'])
    material = json.loads(child['request']['user'])
    from .correction import _slot_operations
    if (material.get('origin_operation_id') != operation_id or material.get('correction_number') != 1
            or _slot_operations(conn, child['job_id']) != [{'operation_id': child['operation_id']}]):
        raise FrameworkError('output_correction_receipt_conflict', 'Null recovery must reuse the first original slot')
    if material['protocol'] != LEGACY_PROTOCOL:
        previous, _ = normalized(previous, contract, origin['request'], protocol=material['protocol'])
    specs = material['repair_specification']
    if not _unfilled(previous, specs, contract):
        return None
    validate_request(conn, child['job_id'], child['request'])
    validate_profile(conn, child['request'], ModelProfile.model_validate(child['profile']))
    expected = {'correction_operation_id': child['operation_id'], 'protocol': material['protocol'],
                'number': 1, 'before': previous, 'candidate': previous, 'diagnostics': fact['diagnostics']}
    if (not strict_equal(fact, expected) or saved['raw_id'] != proof['raw_id'] or
            saved['processing_id'] != 'process-' + digest([operation_id, proof['raw_id'],
                'output-correction/v1:1'])[:32]):
        raise FrameworkError('output_correction_receipt_conflict', 'Null recovery lost its original failed slot')
    captured = OperationService(conn).captured_response(child['operation_id'])
    if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
        return None
    child_receipt = processed_receipt(conn, child['operation_id'])
    patches = child_receipt['result']
    try:
        apply_fields(previous, patches, specs, contract, complete_nulls=False)
    except OutputIssue as old:
        if old.diagnostics != fact['diagnostics']:
            raise FrameworkError('output_correction_receipt_conflict', 'Original retention failure differs')
    else:
        return None
    try:
        decoded = decode_output(apply_fields(previous, patches, specs, contract), contract)
    except OutputIssue:
        return None  # Another defect is not cured by the null-retention change.
    value = {**decoded, 'recovery_protocol': NULL_RETENTION,
        'metadata': {**decoded['metadata'], 'correction_operation_id': child['operation_id'],
            'correction_number': 1, 'child_request_hash': child['request_hash'],
            'child_raw_id': child_receipt['raw_id'], 'child_raw_hash': child_receipt['raw_hash'],
            'original_failed_slot_sha256': digest(saved)}}
    return origin, contract, proof, child_receipt, value


def _null_retention_receipt(conn, operation_id, *, job_id=None, apply=False):
    from .output import processor, _append, _verify_saved
    basis = _null_retention_basis(conn, operation_id)
    if basis is None:
        return None
    origin, contract, proof, child, value = basis
    if job_id:
        from .operations import OperationService
        OperationService(conn)._binding(origin, job_id, publish=False)
    if apply:
        from .context import require_job
        from .service import RuntimeService
        require_job(conn, job_id, publish=True)
        RuntimeService(conn).check_job_dependencies(job_id)
        _append(conn, proof, contract, value=value)
    saved = row(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?',
                (operation_id, proof['raw_id'], processor(contract, value)))
    if not saved:
        return None
    _verify_saved(saved, proof, contract, value)
    return {**child, 'result': value['payload'], 'raw_result': proof['result'],
        'origin_operation_id': operation_id, 'correction_operation_id': child['operation_id'],
        'correction_number': 1, 'correction_receipt_id': saved['processing_id'],
        'semantic_validation_required': True,
        'metadata': {**value['metadata'], 'schema_recovery': NULL_RETENTION}}


def correct(client, operation_id, *, job_id, error):
    from .correction import _child, _append, _history
    from .context import job_scope, require_job
    from .output import processed_receipt
    from .operations import OperationService
    conn = client.db.conn
    origin, contract, proof, previous = _origin(conn, operation_id)
    saved = receipt(conn, operation_id, job_id=job_id)
    saved = saved or _null_retention_receipt(conn, operation_id, job_id=job_id, apply=True)
    if saved:
        client.last_output_receipt = saved
        return saved['result']
    from .output_catalog import _AUTHORS
    if contract.version == 'structured-output/v1' and contract.role in {'policy_author_' + kind for kind in _AUTHORS}:
        raise error  # Keep saved corrections readable; do not purchase new legacy-author rewrites.
    OperationService(conn)._binding(origin, job_id, publish=False)
    try:
        limit = slot_limit(conn, origin)
        for number in range(1, limit + 1):
            old = next((r for n, r in _history(conn, operation_id) if n == number), None)
            protocol = (EMPTY_REVIEW_PROTOCOL if proof.get('missing_final_content')
                        else PROSE_ADAPTATION_PROTOCOL if proof.get('unstructured_source')
                        else PROTOCOL)
            if old:
                from .correction import _slot_operations
                calls = _slot_operations(conn, json.loads(old['result_json'])['job_id'])
                if calls:
                    protocol = json.loads(OperationService(conn).get(calls[0]['operation_id'])['request']['user'])['protocol']
            if protocol != LEGACY_PROTOCOL:
                previous, _ = normalized(previous, contract, origin['request'], protocol=protocol)
            if not old and protocol == PROTOCOL and protocol != LEGACY_PROTOCOL:
                protocol, specs = _choose_protocol(previous, contract)
            else:
                specs = specification(previous, contract, narrow_constraints=(protocol == CONSTRAINT_PROTOCOL))
            if not specs:
                raise OutputIssue('No structural defect remains; the scientific consumer must handle this output')
            capacity = _capacity(conn, origin, number)
            material = repair_material(origin, contract, proof, previous, number, capacity=capacity, protocol=protocol)
            # Existing slot requests are immutable even after a process restart.
            if old:
                from .correction import _slot_operations
                calls = _slot_operations(conn, json.loads(old['result_json'])['job_id'])
                if calls:
                    material = json.loads(OperationService(conn).get(calls[0]['operation_id'])['request']['user'])
                    if material.get('protocol') not in PROTOCOLS or material['previous_output_sha256'] != digest(previous):
                        raise OutputIssue('Original correction slots are already consumed by another recovery')
            specs = material['repair_specification']
            child, saved_op = _child(conn, origin, number, material, job_id)
            child_contract = OutputContract(role='output_correction', schema=material['output_schema'],
                                            semantic_validator='schema-fields/v1')
            candidate = previous
            from copy import copy
            from .correction import _completion_profile, captured_capacity_failure
            child_client = copy(client)
            child_client.profile = (_adaptation_profile(origin, capacity['capacity'] if capacity else None)
                                    if protocol == PROSE_ADAPTATION_PROTOCOL
                                    else _completion_profile(origin, capacity['capacity'] if capacity else None))
            try:
                with job_scope(client.db, child, reference_existing=True):
                    patches = child_client.complete_json(system_for(protocol), canonical(material), job_id=child,
                        kind='output_correction', operation_id=saved_op, output_contract=child_contract)
                child_id = child_client.last_call_id
                candidate = apply_fields(previous, patches, specs, contract)
                from .output_contract import decode_output
                decoded = decode_output(candidate, contract)['payload']
            except FrameworkError as failure:
                child_id = child_client.last_call_id
                child_op = OperationService(conn).get(child_id) if child_id else None
                if not child_op or child_op['request'].get('user') != canonical(material) or not child_op.get('raw'):
                    raise
                rejected = captured_capacity_failure(conn, child_op)
                if not isinstance(failure, OutputIssue) and not rejected:
                    raise
                candidate = failed_candidate(conn, child_op, previous, contract, material)
                _append(conn, origin, number, child_id, {'protocol': protocol, 'number': number,
                    'before': previous, 'candidate': candidate,
                    **({'capacity_failure': rejected} if rejected else {}),
                    'diagnostics': getattr(failure, 'diagnostics', {'code': failure.code, 'message': str(failure)})}, error=failure)
                from .store import transaction, now
                with transaction(conn):
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=? AND status!='failed'",
                                 (str(failure), now(), child))
                if protocol == PROSE_ADAPTATION_PROTOCOL and candidate == previous and not rejected:
                    raise OutputIssue('Prose format adaptation did not recover valid structured fields',
                                      classification='correction_exhausted') from failure
                previous = candidate
                continue
            require_job(conn, job_id, publish=True)
            from .service import RuntimeService
            RuntimeService(conn).check_job_dependencies(job_id)
            payload = {'protocol': protocol, 'number': number, 'before': previous, 'after': decoded,
                       'repair_specification': specs, 'original_output_sha256': digest(proof['result'])}
            processing_id = _append(conn, origin, number, child_id, payload)
            from .store import transaction, now
            with transaction(conn):
                conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=? AND status!='done'",
                             (canonical({'correction_receipt_id': processing_id, 'result': decoded}), now(), child))
            client.last_output_receipt = receipt(conn, operation_id, job_id=job_id)
            return decoded
        raise OutputIssue(f'All {limit} structural recovery attempts were exhausted', classification='correction_exhausted')
    finally:
        client.last_call_id = operation_id


@memoized_read
def receipt(conn, operation_id, *, job_id=None, include_superseded=False):
    from .correction import PROTOCOL as LEDGER, _slot_operations
    from .operations import OperationService
    from .output import processed_receipt
    from .service import RuntimeService
    if not has_table(conn, 'execution_processing'):
        return None
    recovered = _null_retention_receipt(conn, operation_id, job_id=job_id)
    if recovered:
        return recovered
    history = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version LIKE ? ORDER BY processor_version",
                   (operation_id, LEDGER + ':%'))
    values = [r for r in history if json.loads(r['result_json'] or '{}').get('protocol') in PROTOCOLS]
    if not any(r['status'] == 'valid' for r in values):
        return None
    if not include_superseded and any(r['status'] == 'valid' and r not in values and
            r['processor_version'] > values[-1]['processor_version'] for r in history):
        return None
    origin, contract, proof, previous = _origin(conn, operation_id)
    operations = OperationService(conn)
    if job_id:
        operations._binding(origin, job_id, publish=False)
    accepted = None
    for sequence, item in enumerate(values, 1):
        fact = json.loads(item['result_json']); number = fact['number']
        child = operations.get(fact['correction_operation_id'])
        request = child['request']; material = json.loads(request['user'])
        protocol = material['protocol']
        if protocol != LEGACY_PROTOCOL:
            previous, _ = normalized(previous, contract, origin['request'], protocol=protocol)
        expected = repair_material(origin, contract, proof, previous, number,
            collection_repair=material.get('collection_repair') == 'empty-collections/v1',
            capacity=_capacity(conn, origin, number), protocol=protocol)
        from ..domain.live import ModelProfile
        validate_profile(conn, request, ModelProfile.model_validate(child['profile']))
        slot = RuntimeService(conn)._command(f'output-correction:{operation_id}:{number}', {
            'origin_operation_id': operation_id, 'request_hash': origin['request_hash'],
            'raw_hash': origin['raw']['raw_hash'], 'material': material})
        if (number != sequence or number > slot_limit(conn, origin) or item['processor_version'] != f'{LEDGER}:{number}' or
                item['processing_id'] != 'process-' + digest([operation_id, proof['raw_id'], f'{LEDGER}:{number}'])[:32] or
                material != expected or request['system'] != system_for(protocol) or not slot or
                _slot_operations(conn, slot['job_id']) != [{'operation_id': child['operation_id']}] or
                item['raw_id'] != proof['raw_id'] or fact['before'] != previous):
            raise FrameworkError('output_correction_receipt_conflict', 'Schema recovery lost its original field/slot binding')
        if item['status'] == 'invalid':
            candidate = failed_candidate(conn, child, previous, contract, expected)
            if not strict_equal(candidate, fact['candidate']):
                raise FrameworkError('output_correction_receipt_conflict', 'Failed repair differs from its captured field patch')
            previous = candidate
            continue
        child_receipt = processed_receipt(conn, child['operation_id'], job_id=child['job_id'])
        decoded = apply_fields(previous, child_receipt['result'], expected['repair_specification'], contract)
        from .output_contract import decode_output
        decoded = decode_output(decoded, contract)['payload']
        expected_fact = {'correction_operation_id': child['operation_id'], 'protocol': protocol, 'number': number,
            'before': previous, 'after': decoded, 'repair_specification': expected['repair_specification'],
            'original_output_sha256': digest(proof['result'])}
        if accepted is not None or not strict_equal(expected_fact, fact) or item['error_code'] is not None or item['error'] is not None:
            raise FrameworkError('output_correction_receipt_conflict', 'Schema repair has conflicting accepted outputs')
        accepted = {**child_receipt, 'result': decoded,
            'raw_result': (operations.captured_empty_response(operation_id)['content'] if proof.get('missing_final_content')
                           else proof['unstructured_source']['content'] if proof.get('unstructured_source')
                           else proof['result']),
            'origin_operation_id': operation_id, 'correction_operation_id': child['operation_id'],
            'correction_number': number, 'correction_receipt_id': item['processing_id'],
            'semantic_validation_required': True, 'metadata': {'schema_recovery': protocol,
                **({'missing_final_content': proof['missing_final_content']} if proof.get('missing_final_content') else {}),
                **({'unstructured_source': {k: v for k, v in proof['unstructured_source'].items() if k != 'content'}}
                   if proof.get('unstructured_source') else {}),
                **({'representation_projection': material.get('projection', [])} if protocol != LEGACY_PROTOCOL else {}),
                'unconsumed_fields': [{'path': p, 'value': v} for p, v in unknown_fields(previous, contract.output_schema)]}}
    return accepted


def failed_candidate(conn, child, previous, contract, material):
    """Reconstruct retained partial repairs from raw, never trust stored merges."""
    from .operations import OperationService
    from .output_contract import decode_output
    from .correction import captured_capacity_failure
    if captured_capacity_failure(conn, child):
        return previous  # No scientific output was returned; retain every value.
    if _empty_final(conn, child):
        return previous  # An empty field patch consumes its original slot without changing valid content.
    candidate = previous
    raw = None
    try:
        raw = OperationService(conn).saved_result(child['operation_id'])['result']
        patches = decode_output(raw,
                                OutputContract.model_validate(child['request']['output_contract']))['payload']
        candidate = apply_fields(previous, patches, material['repair_specification'], contract)
        decode_output(candidate, contract)
    except FrameworkError as failure:
        if not isinstance(failure, OutputIssue):
            if failure.code == 'operation_not_processed':
                return previous
            raise
        if candidate == previous and isinstance(raw, dict) and isinstance(raw.get('repairs'), list):
            # A malformed sibling field does not erase an independently valid
            # missing check. Only unique, fully validated field patches count.
            from jsonschema import Draft202012Validator
            specs = material['repair_specification']
            allow_path = material.get('protocol') == PROSE_ADAPTATION_PROTOCOL
            schema_defs = (material.get('output_schema') or {}).get('$defs', contract.output_schema.get('$defs', {}))
            choices = repair_schema(specs, contract, allow_path_echo=allow_path, defs=schema_defs)['properties']['repairs']['items']['oneOf']
            kept, fields = [], []
            for spec, schema in zip(specs, choices):
                entries = [p for p in raw['repairs'] if isinstance(p, dict) and p.get('field') == spec['field']]
                if len(entries) == 1 and Draft202012Validator({**schema, '$defs': schema_defs}).is_valid(entries[0]):
                    kept.append(entries[0]); fields.append(spec)
            if kept:
                try:
                    partial = apply_fields(previous, {'repairs': kept}, fields, contract)
                    # A complete output still needs a valid child receipt. This
                    # lane retains partial progress without granting publication.
                    if specification(partial, contract):
                        candidate = partial
                except OutputIssue:
                    pass
            # For prose-format-adaptation/v1 Slot 1 (bootstrapping from empty {}),
            # if the model transcribed a full structured object with only a few leaf
            # reference/enum defects, retain that structured object so Slot 2 fixes
            # only the remaining leaf defects while locking every valid judgment.
            if (material.get('protocol') == PROSE_ADAPTATION_PROTOCOL and previous == {}):
                by_field = {s['field']: s for s in specs}
                existing_fields = {f['field'] for f in fields}
                extra_patches, extra_specs = [], []
                for entry in raw['repairs']:
                    if not isinstance(entry, dict):
                        continue
                    spec = by_field.get(entry.get('field'))
                    if (spec and spec['field'] not in existing_fields
                            and entry.get('operation') == spec['operation'] == 'set'
                            and 'value' in entry):
                        val = entry['value']
                        if spec['path'] == ['items'] and (not isinstance(val, dict) or not val):
                            continue
                        extra_patches.append({'field': spec['field'], 'operation': 'set', 'value': val})
                        extra_specs.append(spec)
                if extra_patches:
                    try:
                        partial = apply_fields(candidate, {'repairs': extra_patches}, extra_specs, contract, complete_nulls=False)
                        next_specs = specification(partial, contract)
                        # Only retain if it materially narrows the defect to leaf fields
                        if next_specs and not any(s['field'] == '/items' for s in next_specs):
                            candidate = partial
                    except (OutputIssue, FrameworkError):
                        pass
        return candidate
    raise FrameworkError('output_correction_receipt_conflict', 'A failed field-repair receipt describes a successful output')


def validate_request(conn, job_id, request):
    """R2 calls the same binding check before a repair child can send."""
    from .correction import _history
    material = json.loads(request['user'])
    origin, contract, proof, previous = _origin(conn, material['origin_operation_id'])
    number = material.get('correction_number')
    protocol = material.get('protocol')
    if (protocol not in PROTOCOLS or type(number) is not int or number < 1 or
            number > (2 if protocol == LEGACY_PROTOCOL else slot_limit(conn, origin)) or
            request['system'] != system_for(protocol)):
        raise FrameworkError('output_correction_unbound', 'Invalid schema recovery slot')
    for prior_number in range(1, number):
        prior = row(conn, "SELECT result_json FROM execution_processing WHERE operation_id=? AND processor_version=?",
                    (origin['operation_id'], f'output-correction/v1:{prior_number}'))
        if prior is None:
            raise FrameworkError('output_correction_unbound', 'Second repair needs its first retained failure')
        from .operations import OperationService
        fact = json.loads(prior['result_json'])
        child = OperationService(conn).get(fact['correction_operation_id'])
        validate_request(conn, child['job_id'], child['request'])
        old_material = json.loads(child['request']['user'])
        if old_material['protocol'] != LEGACY_PROTOCOL:
            previous, _ = normalized(previous, contract, origin['request'], protocol=old_material['protocol'])
        previous = failed_candidate(conn, child, previous, contract, old_material)
        if not strict_equal(previous, fact.get('candidate')):
            raise FrameworkError('output_correction_unbound', 'Second repair must retain the verified first failure')
    if protocol != LEGACY_PROTOCOL:
        previous, _ = normalized(previous, contract, origin['request'], protocol=protocol)
    expected = repair_material(origin, contract, proof, previous, number,
        collection_repair=material.get('collection_repair') == 'empty-collections/v1',
        capacity=_capacity(conn, origin, number), protocol=protocol)
    expected_contract = OutputContract(role='output_correction', schema=expected['output_schema'],
                                      semantic_validator='schema-fields/v1')
    if material != expected or request['output_contract'] != expected_contract.model_dump(mode='json', by_alias=True):
        raise FrameworkError('output_correction_unbound', 'Schema repair must retain exact original fields and materials')
    from .service import RuntimeService
    slot = RuntimeService(conn)._command(f"output-correction:{origin['operation_id']}:{number}", {
        'origin_operation_id': origin['operation_id'], 'request_hash': origin['request_hash'],
        'raw_hash': origin['raw']['raw_hash'], 'material': material})
    job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (job_id,))
    payload = json.loads(job['payload']) if job else {}
    if not slot or slot['job_id'] != job_id and payload.get('origin_correction_job') != slot['job_id']:
        raise FrameworkError('output_correction_unbound', 'Schema repair must own its original correction slot')
    return True


def preview(conn, operation_id):
    """A read-only projection for the existing pending-output and UI consumers."""
    from .capacity_recovery import preview as capacity_preview
    capacity = capacity_preview(conn, operation_id)
    if capacity:
        return capacity
    from .operations import OperationService
    from .correction import _history, _slot_operations, PROTOCOL as LEDGER
    operation = OperationService(conn).get(operation_id)
    if not operation or not operation['request'].get('output_contract'):
        return None
    contract = OutputContract.model_validate(operation['request']['output_contract'])
    if not eligible(contract):
        return None
    recovered = _null_retention_basis(conn, operation_id)
    if recovered:
        return {'mode': 'schema_repair', 'status': 'available_to_original_consumer',
            'recovery_kind': NULL_RETENTION, 'remaining_attempts': 0,
            'attempt_limit': 2, 'model_calls_required': 0, 'semantic_validation_required': True}
    try:
        saved = receipt(conn, operation_id)
        from .output_catalog import _AUTHORS
        if not saved and contract.version == 'structured-output/v1' and contract.role in {'policy_author_' + kind for kind in _AUTHORS}:
            return None
        origin, contract, proof, original = _origin(conn, operation_id, preview=True)
        if not saved:
            from .output import _decode_proof
            try:
                _decode_proof(proof, contract, origin['request'])
            except OutputIssue:
                pass
            else:
                # Local interpretation has already resolved the shape. A
                # semantic rejection must not advertise another shape repair
                # and repeatedly schedule the same pending consumer.
                return None
        specs = specification(original, contract)
    except FrameworkError:
        return None
    if not specs and not saved:
        return None
    history = _history(conn, operation_id)
    used = len(history)
    pending = False
    saved_raw = False
    capacity_failure = None
    pending_blocker = {}
    if not saved:
        for number, slot in history:
            fact = row(conn, 'SELECT status,result_json FROM execution_processing WHERE operation_id=? AND processor_version=?',
                       (operation_id, f'{LEDGER}:{number}'))
            calls = _slot_operations(conn, json.loads(slot['result_json'])['job_id'])
            if not fact:
                pending = True
                child = OperationService(conn).get(calls[0]['operation_id']) if len(calls) == 1 else None
                saved_raw = bool(child and child.get('selected_raw_id'))
                from .correction import captured_capacity_failure
                capacity_failure = captured_capacity_failure(conn, child)
                if child and not capacity_failure:
                    if child['transport_status'] in {'dispatching', 'outcome_unknown'}:
                        pending_blocker = {'status': 'waiting_original_correction',
                            'operation_id': child['operation_id'], 'reason': 'Reconcile the original correction response'}
                    elif saved_raw:
                        try:
                            captured = OperationService(conn).captured_response(child['operation_id'])
                            if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
                                raise OutputIssue('The original correction has no complete settled response')
                        except FrameworkError as error:
                            pending_blocker = {'status': 'blocked', 'operation_id': child['operation_id'],
                                'reason': str(error)}
                break
            if fact['status'] == 'invalid' and len(calls) == 1:
                child = OperationService(conn).get(calls[0]['operation_id'])
                material = json.loads(child['request']['user'])
                if material.get('protocol') in PROTOCOLS and material['protocol'] != LEGACY_PROTOCOL:
                    original, _ = normalized(original, contract, origin['request'], protocol=material['protocol'])
                candidate = failed_candidate(conn, child, original, contract, material)
                if not strict_equal(candidate, json.loads(fact['result_json'])['candidate']):
                    return {'status': 'blocked', 'remaining_attempts': 0, 'reason': 'Repair candidate receipt mismatch'}
                original = candidate
        original, _ = normalized(original, contract, origin['request'])
        specs = specification(original, contract)
    from ..policy.failure_recovery import correction_allowance
    limit = slot_limit(conn, operation)
    remaining = min(limit-used, correction_allowance(conn, operation))
    quote = {}
    if not saved and not pending and remaining > 0:
        from .correction import _request_quote
        capacity = _capacity(conn, origin, used+1)
        if proof.get('missing_final_content'):
            protocol = EMPTY_REVIEW_PROTOCOL
        elif proof.get('unstructured_source'):
            protocol = PROSE_ADAPTATION_PROTOCOL
        elif PROTOCOL != LEGACY_PROTOCOL:
            protocol, _ = _choose_protocol(original, contract)
        else:
            protocol = PROTOCOL
        material = repair_material(origin, contract, proof, original, used+1, capacity=capacity, protocol=protocol)
        child = OutputContract(role='output_correction', schema=material['output_schema'], semantic_validator='schema-fields/v1')
        quote = _request_quote(conn, origin, proof, material, child, system_for(protocol), protocol,
                               capacity=capacity['capacity'] if capacity else None)
    return {**quote, 'mode': 'schema_repair', 'status': 'corrected_pending_consumer' if saved else
            'available_to_original_consumer' if remaining > 0 or pending else 'exhausted',
            'remaining_attempts': max(0, remaining), 'consumer_valid': bool(saved),
            'attempt_limit': limit, 'legacy_projection_continuation': limit > 2,
            'consumer_correctable': bool(specs), 'repair_fields': [s['field'] for s in specs],
            'existing_attempt_pending': pending,
            **({'recovery_kind': 'reduce_child_output_capacity', 'capacity_failure': capacity_failure,
                'next_output_limit': capacity_failure['output_limit'] // 2,
                'retained_fee_microusd': sum(a['held_microusd'] for a in child['attempts'])}
               if capacity_failure else {}),
            'model_calls_required': 0 if saved or saved_raw or pending_blocker else 1,
            'semantic_validation_required': True, **pending_blocker}
