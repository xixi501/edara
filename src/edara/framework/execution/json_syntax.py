"""Bounded, versioned container syntax proofs without model or scientific choices."""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re

from ..domain.contracts import FrameworkError

RULE_VERSION = "json-single-closure/v1"
SHAPE_RULE_VERSION = "json-contract-closure/v1"
REDUNDANT_RULE_VERSION = "json-redundant-closures/v1"
IDENTICAL_RULE_VERSION = "json-identical-members/v1"
EMPTY_RULE_VERSION = "json-empty-members/v1"
EMPTY_KEY_RULE_VERSION = "json-empty-key-array-member/v1"
FENCED_RULE_VERSION = "json-fenced-object-notes/v1"
OPEN_FENCED_RULE_VERSION = "json-open-fenced-object/v1"
FIELD_HEADER_RULE_VERSION = "json-schema-field-header/v1"
LITERAL_SYNTAX_RULE_VERSION = "json-literal-syntax/v1"
COMPOSED_RULE_VERSION = "json-composed-syntax/v1"
MAX_CLOSER_REMOVALS = 2
MAX_CLOSER_INSERTIONS = 2
MAX_CLOSER_CANDIDATES = 4096
MAX_CONTRACT_CANDIDATES = 16384
MAX_CONTENT_BYTES = 256 * 1024
MAX_BOUNDARIES = 2048
MAX_LITERAL_EDITS = 32
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


class _Pairs(tuple):
    """Keep duplicate keys until every possible structure has been compared."""


def _error(message, code="json_recovery_ineligible"):
    return FrameworkError(code, message)


def _reject_constant(value):
    raise ValueError("Nonfinite JSON constant: " + value)


def _structure(text):
    value = json.loads(text, object_pairs_hook=_Pairs, parse_constant=_reject_constant,
                       parse_int=lambda token: ("integer", token), parse_float=lambda token: ("number", token))

    def freeze(item):
        if isinstance(item, _Pairs):
            return ("object", tuple((key, freeze(child)) for key, child in item))
        if isinstance(item, list):
            return ("array", tuple(freeze(child) for child in item))
        return item

    return freeze(value)


def _body_span(content):
    stripped = content.strip()
    start = len(content) - len(content.lstrip())
    if not stripped.startswith("```"):
        return start, start + len(stripped), "plain"
    lines = stripped.splitlines(keepends=True)
    if (len(lines) < 3 or lines[0].strip().casefold() not in {"```", "```json"}
            or lines[-1].strip() != "```"):
        raise _error("Only one complete JSON code fence can be recovered")
    return start + len(lines[0]), start + sum(map(len, lines[:-1])), "json_fence"


def _boundaries(text):
    """Choose one position per token gap; whitespace placements are equivalent."""
    positions, index = [0], 0
    while index < len(text):
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if char == '"':
            try:
                _, index = json.decoder.scanstring(text, index + 1, True)
            except ValueError as error:
                raise _error("A missing or invalid string cannot be repaired by closing a container") from error
        elif char in "{}[]:,":
            index += 1
        elif char in "-0123456789":
            match = _NUMBER.match(text, index)
            if not match:
                raise _error("An incomplete numeric value cannot be recovered")
            index = match.end()
        else:
            literal = next((word for word in ("true", "false", "null") if text.startswith(word, index)), None)
            if literal is None:
                raise _error("Recovery cannot add or replace a JSON value or token")
            index += len(literal)
        positions.append(index)
        if len(positions) > MAX_BOUNDARIES:
            raise _error("The token boundary limit prevents an exhaustive recovery proof", "json_recovery_resource_limit")
    return positions


def _strict_object(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON object field")
            result[key] = value
        return result

    def finite(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("Nonfinite JSON number")
        return value

    result = json.loads(text, object_pairs_hook=unique, parse_constant=_reject_constant, parse_float=finite)
    if not isinstance(result, dict):
        raise ValueError("The recovered JSON must be one object")
    return result


def _fenced_span(content, *, require_notes=True):
    """Extract one fenced JSON span and validated non-JSON surrounding prose notes."""
    try:
        encoded_content = content.encode('utf-8') if isinstance(content, str) else b''
    except UnicodeEncodeError as error:
        raise _error('Captured text must be valid Unicode') from error
    if not encoded_content or len(encoded_content) > MAX_CONTENT_BYTES:
        raise _error('Fenced interpretation requires bounded captured text')
    lines = content.splitlines(keepends=True)
    markers = [i for i, line in enumerate(lines) if line.lstrip().startswith('```')]
    open_fence = len(markers) == 1
    if (len(markers) not in {1, 2} or lines[markers[0]].strip().casefold() not in {'```', '```json'}
            or not open_fence and lines[markers[1]].strip() != '```'):
        raise _error('Exactly one JSON presentation fence is required')
    first, last = markers[0], len(lines) if open_fence else markers[1]
    start, end = sum(map(len, lines[:first+1])), sum(map(len, lines[:last]))
    notes = [{'position': place, 'text': text} for place, text in (
        ('before', ''.join(lines[:first])), ('after', ''.join(lines[last+1:]))) if text.strip()]
    if (require_notes and not notes and not open_fence) or any(
            any(token in item['text'] for token in ('{', '}', '[', ']')) for item in notes):
        raise _error('Surrounding text must be prose, without another structured payload')
    for item in notes:
        try:
            json.loads(item['text'])
        except ValueError:
            continue
        raise _error('Another JSON value outside the fence is ambiguous')
    return encoded_content, start, end, open_fence, notes


def recover_fenced_object(content):
    """One complete structured object; surrounding prose remains recorded notes.

    Never choose among JSON objects, repair the enclosed values, or treat prose
    as an instruction or scientific decision. The full output contract follows.
    An open presentation fence is harmless only if its entire remaining body
    is already one complete strict object; no missing JSON token is inferred.
    """
    encoded_content, start, end, open_fence, notes = _fenced_span(content)
    try:
        result = _strict_object(content[start:end])
    except (ValueError, TypeError, RecursionError) as error:
        raise _error('The enclosed object must already be complete strict JSON') from error
    encoded = json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return {'result': result, 'proof': {'rule_version': OPEN_FENCED_RULE_VERSION if open_fence else FENCED_RULE_VERSION,
        'original_sha256': hashlib.sha256(encoded_content).hexdigest(),
        'result_sha256': hashlib.sha256(encoded.encode()).hexdigest(),
        'body_span': [start, end], 'offset_unit': 'unicode_codepoint',
        'unconsumed_text': notes, 'structured_content_equal': True}}


def _collapse_identical_tree(body):
    """Collapse repeated object members only when every occurrence is strictly identical."""
    from .output_contract import strict_equal
    try:
        tree = json.loads(body, object_pairs_hook=_Pairs, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError) as error:
        raise _error("Duplicate-member interpretation requires a complete JSON object") from error
    repeated = []

    def visit(node, path):
        if isinstance(node, _Pairs):
            result, counts = {}, {}
            for key, child in node:
                value = visit(child, [*path, key])
                if key in result and not strict_equal(result[key], value):
                    raise _error("Conflicting duplicate JSON members have no unique value", "json_recovery_ambiguous")
                result[key] = value
                counts[key] = counts.get(key, 0) + 1
            repeated.extend({"path": [*path, key], "occurrences": count}
                            for key, count in counts.items() if count > 1)
            return result
        if isinstance(node, list):
            return [visit(child, [*path, index]) for index, child in enumerate(node)]
        if isinstance(node, float) and not math.isfinite(node):
            raise _error("Nonfinite JSON values cannot be interpreted")
        return node

    try:
        result = visit(tree, [])
    except RecursionError as error:
        raise _error("JSON nesting exceeds the local interpretation bound", "json_recovery_resource_limit") from error
    if not isinstance(tree, _Pairs) or not repeated:
        raise _error("No identical duplicate members in a complete object")
    return result, repeated


def recover_identical_members(content):
    """Interpret repeated members only when all their JSON values are identical.

    Parse the entire object with pairs intact. No first/last-wins choice, schema
    preference, substring salvage or change to the original response is allowed.
    """
    if not isinstance(content, str):
        raise _error("Duplicate-member interpretation requires text")
    try:
        original_bytes = content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _error("Captured content is not valid UTF-8") from error
    if len(original_bytes) > MAX_CONTENT_BYTES:
        raise _error("Duplicate-member interpretation exceeds its text bound", "json_recovery_resource_limit")
    start, end, wrapper = _body_span(content)
    result, repeated = _collapse_identical_tree(content[start:end])
    encoded = json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"result": result, "proof": {"rule_version": IDENTICAL_RULE_VERSION, "wrapper": wrapper,
        "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "result_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "duplicate_members": repeated, "scientific_content_equal": True}}


def recover_empty_members(content, schema):
    """Prove an empty duplicate cannot occupy its frozen container position.

    Scalar constraints never select a value. Every non-placeholder occurrence
    must agree strictly; the full consumer still validates the retained value.
    """
    from copy import deepcopy
    from jsonschema import Draft202012Validator, validators
    from referencing import Registry
    from referencing.exceptions import NoSuchResource
    from .output_contract import strict_equal
    if not isinstance(content, str):
        raise _error('Duplicate-member interpretation requires text')
    try:
        raw = content.encode('utf-8')
        if len(raw) > MAX_CONTENT_BYTES:
            raise _error('Duplicate-member interpretation exceeds its text bound', 'json_recovery_resource_limit')
        start, end, wrapper = _body_span(content)
        tree = json.loads(content[start:end], object_pairs_hook=_Pairs, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError) as error:
        raise _error('Empty-member interpretation requires a complete JSON object') from error
    duplicates = []
    def visit(node, path):
        if isinstance(node, _Pairs):
            groups = {}
            for key, child in node:
                groups.setdefault(key, []).append(visit(child, [*path, key]))
            result = {}
            for key, values in groups.items():
                distinct = []
                for value in values:
                    if not any(strict_equal(value, previous) for previous in distinct):
                        distinct.append(value)
                populated = [v for v in distinct if v is not None and not (type(v) is str and v == '')]
                if len(distinct) > 1:
                    if len(populated) != 1 or not isinstance(populated[0], (dict, list)) or not populated[0]:
                        raise _error('Conflicting populated duplicate members', 'json_recovery_ambiguous')
                    duplicates.append({'path': [*path, key], 'occurrences': len(values),
                        'members': values, 'retained': populated[0],
                        'placeholders': [v for v in distinct if v is None or type(v) is str and v == '']})
                result[key] = populated[0] if len(distinct) > 1 else distinct[0]
            return result
        if isinstance(node, list):
            return [visit(child, [*path, i]) for i, child in enumerate(node)]
        if isinstance(node, float) and not math.isfinite(node):
            raise _error('Nonfinite JSON cannot be interpreted')
        return node
    try:
        result = visit(tree, [])
    except RecursionError as error:
        raise _error('JSON nesting exceeds the local interpretation bound', 'json_recovery_resource_limit') from error
    if not isinstance(tree, _Pairs) or not duplicates:
        raise _error('No incompatible empty duplicate candidates')
    if len(duplicates) > 64:
        raise _error('Too many duplicate positions', 'json_recovery_resource_limit')
    shape = _shape_schema(schema, collection_selection=False)
    Draft202012Validator.check_schema(shape)
    def no_remote(uri):
        raise NoSuchResource(ref=uri)
    validator_type = validators.extend(Draft202012Validator, {'oneOf': Draft202012Validator.VALIDATORS['anyOf']})
    validator = validator_type(shape, registry=Registry(retrieve=no_remote))
    if not validator.is_valid(result):
        raise _error('Retained object does not fit the frozen field/container shape')
    for item in duplicates:
        for placeholder in item['placeholders']:
            alternative = deepcopy(result)
            parent = alternative
            for part in item['path'][:-1]:
                parent = parent[part]
            parent[item['path'][-1]] = placeholder
            if validator.is_valid(alternative):
                raise _error('An explicit empty value also fits the frozen shape', 'json_recovery_ambiguous')
    encode = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode()
    return {'result': result, 'proof': {'rule_version': EMPTY_RULE_VERSION, 'wrapper': wrapper,
        'original_sha256': hashlib.sha256(raw).hexdigest(), 'result_sha256': hashlib.sha256(encode(result)).hexdigest(),
        'shape_schema_sha256': hashlib.sha256(encode(shape)).hexdigest(), 'duplicate_members': duplicates,
        'value_constraints_used': False, 'scientific_content_equal': True}}


def recover_empty_key_array_member(content):
    """Join one split array object with an identical ``evidence_id``.

    The malformed delivery has the form
    ``{"": {"evidence_id": X}, "evidence_id": X, ...}``. Only the exact same
    JSON string on both sides is accepted; every position is tested and exactly
    one repaired strict-JSON structure must result.
    """
    if not isinstance(content, str):
        raise _error("Empty-key recovery requires captured text")
    try:
        original = content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _error("Captured content is not valid UTF-8") from error
    if len(original) > MAX_CONTENT_BYTES:
        raise _error("Empty-key recovery exceeds its text bound", "json_recovery_resource_limit")
    start, end, wrapper = _body_span(content)
    body = content[start:end]
    try:
        _strict_object(body)
    except (ValueError, TypeError, RecursionError):
        pass
    else:
        raise _error("Complete JSON needs no empty-key recovery")
    string = r'("(?:[^"\\]|\\.)*")'
    pattern = re.compile(
        r'(?<=,)\s*""\s*:\s*\{\s*"evidence_id"\s*:\s*' + string +
        r'\s*\}\s*,\s*"evidence_id"\s*:\s*\1\s*,')
    matches = list(pattern.finditer(body))
    if not matches or len(matches) > 64:
        raise _error("No bounded empty-key array member can be recovered")
    candidates = []
    for match in matches:
        candidate = body[:match.start()] + '{"evidence_id":' + match.group(1) + ',' + body[match.end():]
        try:
            value = _strict_object(candidate)
        except (ValueError, TypeError, RecursionError):
            continue
        candidates.append((match, candidate, value))
    if len(candidates) != 1:
        raise _error("Empty-key recovery has no unique structural result",
                     "json_recovery_ambiguous" if candidates else "json_recovery_ineligible")
    match, candidate, value = candidates[0]
    absolute_start, absolute_end = start + match.start(), start + match.end()
    repaired = content[:absolute_start] + content[absolute_end:]
    return {"result": value, "repaired_content": repaired, "proof": {
        "rule_version": EMPTY_KEY_RULE_VERSION, "operation": "join_split_evidence_member",
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "repaired_sha256": hashlib.sha256(repaired.encode("utf-8")).hexdigest(),
        "offset": absolute_start, "end_offset": absolute_end,
        "offset_unit": "unicode_codepoint", "removed": content[absolute_start:absolute_end],
        "retained_evidence_id": json.loads(match.group(1)),
        "structural_candidates": 1, "syntactic_candidates": len(matches),
        "exhaustive": True, "wrapper": wrapper, "value_constraints_used": False}}


def _source(content):
    if not isinstance(content, str):
        raise _error("Recovery requires captured text")
    try:
        original_bytes = content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _error("Captured content is not valid UTF-8 text") from error
    if len(original_bytes) > MAX_CONTENT_BYTES:
        raise _error("The content size limit prevents an exhaustive recovery proof", "json_recovery_resource_limit")
    start, end, wrapper = _body_span(content)
    body = content[start:end]
    try:
        _structure(body)
    except RecursionError as error:
        raise _error("JSON nesting exceeds the local parser limit", "json_recovery_resource_limit") from error
    except (ValueError, TypeError):
        pass
    else:
        raise _error("Complete JSON needs no missing-closure recovery")
    positions = _boundaries(body)  # Exhaust resource checks before accepting any candidate.
    return original_bytes, start, wrapper, body, positions


def recover_single_closure(content: str, *, _object_parser=_strict_object) -> dict:
    """Keep the historical syntax-only proof unchanged; never choose by schema."""
    original_bytes, start, wrapper, body, positions = _source(content)
    selected = structure = None
    syntactic_candidates = 0
    for offset in positions:
        for char in ("}", "]"):
            candidate = body[:offset] + char + body[offset:]
            try:
                tree = _structure(candidate)
            except RecursionError as error:
                raise _error("JSON nesting prevents an exhaustive recovery proof", "json_recovery_resource_limit") from error
            except (ValueError, TypeError):
                continue
            syntactic_candidates += 1
            if selected is not None and tree != structure:
                raise _error("One closure permits different JSON structures", "json_recovery_ambiguous")
            if selected is None:
                selected, structure = (offset, char, candidate), tree
    if selected is None:
        raise _error("No complete JSON object can be recovered by one container closure")
    offset, char, candidate = selected
    try:
        result = _object_parser(candidate)
    except (ValueError, TypeError) as error:
        raise _error("The unique recovered structure violates strict JSON: " + str(error)) from error
    offset += start
    repaired = content[:offset] + char + content[offset:]
    return {"result": result, "repaired_content": repaired, "proof": {
        "rule_version": RULE_VERSION,
        "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "repaired_sha256": hashlib.sha256(repaired.encode("utf-8")).hexdigest(),
        "offset": offset, "offset_unit": "unicode_codepoint", "char": char,
        "structural_candidates": 1, "syntactic_candidates": syntactic_candidates,
        "exhaustive": True, "token_boundaries": len(positions), "wrapper": wrapper}}


def recover_container_syntax(content: str, *, _object_parser=_strict_object) -> dict:
    """One redundant terminal closer, or the unchanged historical insertion proof."""
    try:
        bounded=isinstance(content,str) and len(content.encode('utf8')) <= MAX_CONTENT_BYTES
    except UnicodeEncodeError:
        bounded=False
    if bounded:
        start,end,wrapper=_body_span(content)
        body=content[start:end]
        if body and body[-1] in '}]':
            try:
                value=_object_parser(body[:-1])
            except (ValueError,TypeError,RecursionError):
                pass
            else:
                offset=end-1;repaired=content[:offset]+content[offset+1:]
                return {'result':value,'repaired_content':repaired,'proof':{
                    'rule_version':'json-single-extra-closure/v1','operation':'remove',
                    'original_sha256':hashlib.sha256(content.encode()).hexdigest(),
                    'repaired_sha256':hashlib.sha256(repaired.encode()).hexdigest(),
                    'offset':offset,'offset_unit':'unicode_codepoint','char':body[-1],
                    'structural_candidates':1,'syntactic_candidates':1,'exhaustive':True,'wrapper':wrapper}}
    return recover_single_closure(content, _object_parser=_object_parser)


def recover_redundant_closures(content: str, *, _object_parser=_strict_object) -> dict:
    """Prove the unique minimal deletion of bounded redundant closing tokens.

    Every nondeleted character, including numeric lexemes and object order, is
    preserved. No schema or scientific value chooses between possible trees.
    """
    from itertools import combinations, product
    original_bytes, start, wrapper, body, positions = _source(content)
    tokens = [(end-1,body[end-1]) for end in positions[1:] if body[end-1] in '{}[]']
    counts = {char:sum(token == char for _,token in tokens) for char in '{}[]'}
    excess = {'}':counts['}']-counts['{'], ']':counts[']']-counts['[']}
    edits = sum(excess.values())
    if any(value < 0 for value in excess.values()) or not 1 <= edits <= MAX_CLOSER_REMOVALS:
        raise _error('Only bounded excess closing containers can be removed')
    closers = {char:[offset for offset,token in tokens if token == char] for char in '}]'}
    candidate_count = math.prod(math.comb(len(closers[char]),excess[char]) for char in '}]')
    if candidate_count > MAX_CLOSER_CANDIDATES:
        raise _error('The deletion candidate limit prevents an exhaustive proof','json_recovery_resource_limit')
    selected = structure = result = None
    matches = []
    for groups in product(*(combinations(closers[char],excess[char]) for char in '}]')):
        offsets = tuple(sorted(offset for group in groups for offset in group))
        removed = set(offsets)
        candidate = ''.join(char for i,char in enumerate(body) if i not in removed)
        try:
            tree = _structure(candidate)
        except RecursionError as error:
            raise _error('JSON nesting prevents an exhaustive deletion proof','json_recovery_resource_limit') from error
        except (ValueError,TypeError):
            continue
        if selected is not None and tree != structure:
            raise _error('Minimal closer deletions permit different JSON structures','json_recovery_ambiguous')
        try:
            value = _object_parser(candidate)
        except (ValueError,TypeError) as error:
            raise _error('A possible deletion has duplicate fields, nonfinite values or a nonobject root',
                         'json_recovery_ambiguous') from error
        matches.append([start+offset for offset in offsets])
        if selected is None:
            selected,structure,result = offsets,tree,value
    if selected is None:
        raise _error('No complete JSON object can be recovered by bounded closer deletion')
    absolute = {start+offset for offset in selected}
    repaired = ''.join(char for i,char in enumerate(content) if i not in absolute)
    return {'result':result,'repaired_content':repaired,'proof':{
        'rule_version':REDUNDANT_RULE_VERSION,'operation':'remove',
        'original_sha256':hashlib.sha256(original_bytes).hexdigest(),
        'repaired_sha256':hashlib.sha256(repaired.encode()).hexdigest(),
        'edits':[{'offset':offset,'char':content[offset]} for offset in sorted(absolute)],
        'offset_unit':'unicode_codepoint','minimal_edit_count':edits,
        'max_closer_removals':MAX_CLOSER_REMOVALS,'candidate_limit':MAX_CLOSER_CANDIDATES,
        'examined_candidates':candidate_count,'structural_candidates':1,
        'syntactic_candidates':len(matches),'equivalent_deletions':matches,
        'exhaustive':True,'token_boundaries':len(positions),'wrapper':wrapper,
        'value_constraints_used':False}}


def _shape_schema(schema, *, collection_selection=True):
    """Relax scalar constraints; retain only declared fields and container shape.

    Value-bearing keywords (``const``/``enum``/length or membership bounds) are
    dropped: they can never select an insertion point. Conditional and
    ``contains`` subschemas keep their projected structure so a frozen contract
    such as a Pydantic wire model remains usable, while their values still do
    not act as a repair oracle. Unsupported keywords that could move a local
    reference or change ownership remain rejected.
    """
    annotations = {"title", "description", "default", "examples", "$comment", "$schema",
                   "deprecated", "readOnly", "writeOnly"}
    values = {"enum", "const", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
              "multipleOf", "minLength", "maxLength", "pattern", "format", "minItems", "maxItems",
              "uniqueItems", "minProperties", "maxProperties"}
    if not collection_selection:
        # Candidate membership is checked by the full output contract. Dropping
        # these selection/closure restrictions only relaxes this shape proof;
        # they cannot choose which populated duplicate survives. Historical
        # closure processors retain their original supported schema set.
        values |= {'contains', 'minContains', 'maxContains', 'unevaluatedProperties'}
    maps = {"properties", "$defs", "definitions"}
    lists = {"allOf", "anyOf", "oneOf", "prefixItems"}
    single = {"items", "additionalProperties", "if", "then", "else"}
    if collection_selection:
        single = single | {"contains", "unevaluatedProperties"}
    else:
        values |= {"contains", "minContains", "maxContains", "unevaluatedProperties"}
    count = 0

    def project(node, depth=0):
        nonlocal count
        count += 1
        if count > 4096 or depth > 64:
            raise _error("Frozen schema exceeds the structural proof limit", "json_recovery_resource_limit")
        if isinstance(node, bool):
            return node
        if not isinstance(node, dict) or set(node) - annotations - values - maps - lists - single - {"type", "required", "$ref"}:
            raise _error("Frozen schema contains unsupported structural rules")
        if "$ref" in node and not (node["$ref"] == "#" or node["$ref"].startswith("#/")):
            raise _error("Structural proof requires frozen local schema references")
        result = {k: node[k] for k in ("type", "required", "$ref") if k in node}
        for key in maps & node.keys():
            result[key] = {name: project(child, depth + 1) for name, child in node[key].items()}
        for key in single & node.keys():
            result[key] = project(node[key], depth + 1)
        for key in lists & node.keys():
            result[key] = [project(child, depth + 1) for child in node[key]]
        return result

    return project(schema)


def recover_contract_closure(content: str, schema: dict, *, _object_parser=_strict_object) -> dict:
    """Prove one field binding under the ORIGINAL contract, adding bounded closers.

    At most :data:`MAX_CLOSER_INSERTIONS` adjacent closing containers may be
    restored at one token boundary. This never validates scientific values or
    fills required content. The caller must subsequently validate the full
    frozen schema, references and consumer.
    """
    from jsonschema import Draft202012Validator, validators
    from referencing import Registry
    from referencing.exceptions import NoSuchResource

    original_bytes, start, wrapper, body, positions = _source(content)
    shape = _shape_schema(schema)
    Draft202012Validator.check_schema(shape)
    insertions = ["".join(chars) for size in range(1, MAX_CLOSER_INSERTIONS + 1)
                  for chars in itertools.product("}]", repeat=size)]
    if len(positions) * len(insertions) > MAX_CONTRACT_CANDIDATES:
        raise _error("The insertion candidate limit prevents an exhaustive structural proof",
                     "json_recovery_resource_limit")

    def no_remote(uri):
        raise NoSuchResource(ref=uri)

    shape_validator = validators.extend(Draft202012Validator, {"oneOf": Draft202012Validator.VALIDATORS["anyOf"]})
    validator = shape_validator(shape, registry=Registry(retrieve=no_remote))
    selected = structure = None
    syntax_trees, rejected, matches = set(), [], []
    syntactic_candidates = 0
    for offset in positions:
        for chars in insertions:
            candidate = body[:offset] + chars + body[offset:]
            try:
                tree = _structure(candidate)
            except RecursionError as error:
                raise _error("Nesting prevents a complete structural proof", "json_recovery_resource_limit") from error
            except (ValueError, TypeError):
                continue
            syntactic_candidates += 1
            syntax_trees.add(tree)
            try:
                value = _object_parser(candidate)
            except (ValueError, TypeError) as error:
                # Never select an alternative by discarding a duplicate-key tree.
                raise _error("A candidate has duplicate fields or nonfinite values; field ownership is unsafe",
                             "json_recovery_ambiguous") from error
            try:
                failures = list(validator.iter_errors(value))
            except RecursionError as error:
                raise _error("Schema nesting prevents a complete structural proof", "json_recovery_resource_limit") from error
            restored = [{"offset": start + offset + index, "char": char} for index, char in enumerate(chars)]
            if failures:
                rejected.append({"offset": start + offset, "chars": chars,
                    "structural_errors": [{"path": list(e.absolute_path), "keyword": e.validator} for e in failures]})
                continue
            if selected is not None and tree != structure:
                raise _error("Frozen field structure still permits different JSON meanings", "json_recovery_ambiguous")
            matches.append({"offset": start + offset, "chars": chars, "insertions": restored})
            # Equivalent adjacent closing tokens have one tree; prefer the last position.
            selected, structure = (offset, chars, candidate, value), tree
    if selected is None:
        raise _error("No bounded closure satisfies the original field structure")
    offset, chars, candidate, result = selected
    absolute = start + offset
    repaired = content[:absolute] + chars + content[absolute:]
    encode = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {"result": result, "repaired_content": repaired, "proof": {
        "rule_version": SHAPE_RULE_VERSION, "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "repaired_sha256": hashlib.sha256(repaired.encode()).hexdigest(),
        "schema_sha256": hashlib.sha256(encode(schema)).hexdigest(),
        "shape_schema_sha256": hashlib.sha256(encode(shape)).hexdigest(),
        "offset": absolute, "offset_unit": "unicode_codepoint", "char": chars[-1], "chars": chars,
        "insertions": [{"offset": absolute + index, "char": char} for index, char in enumerate(chars)],
        "minimal_edit_count": len(chars), "max_closer_insertions": MAX_CLOSER_INSERTIONS,
        "syntax_structures": len(syntax_trees), "syntactic_candidates": syntactic_candidates,
        "structural_candidates": 1, "equivalent_insertions": matches, "rejected_insertions": rejected,
        "exhaustive": True, "token_boundaries": len(positions), "wrapper": wrapper,
        "value_constraints_used": False}}


def recover_field_header(content, schema, *, _object_parser=_strict_object):
    """One damaged field header, one declared owner, unchanged value bytes.

    Only the header at the first colon error may change. It cannot contain a
    container delimiter, escape, populated quoted token or another JSON value.
    Every possible value start within the bounded header is checked; scalar
    schema constraints cannot select a favorable scientific interpretation.
    """
    from .output_diagnostics import _resolved
    try:
        encoded = content.encode('utf-8') if isinstance(content, str) else b''
    except UnicodeEncodeError as error:
        raise _error('Field header recovery requires valid Unicode') from error
    if not encoded or len(encoded) > MAX_CONTENT_BYTES:
        raise _error('Field header recovery requires bounded captured text')
    start, end, wrapper = _body_span(content)
    body = content[start:end]
    try:
        _strict_object(body)
    except json.JSONDecodeError as error:
        if error.msg != "Expecting ':' delimiter":
            raise _error('The first syntax defect is not a field header') from error
        failure = error.pos
    except (ValueError, TypeError, RecursionError) as error:
        raise _error('Field header recovery requires unambiguous JSON values') from error
    else:
        raise _error('Valid JSON does not need header recovery')
    index, field, field_end = 0, None, 0
    while index < failure:
        if body[index] == '"':
            field_start = index
            field, index = json.decoder.scanstring(body, index + 1, True)
            field_end = index
        else:
            index += 1
    if not isinstance(field, str) or body[field_end:failure].strip() or not field.strip():
        raise _error('No complete field label precedes the syntax defect')
    key = field.strip()
    matches = []
    for offset in range(failure, min(len(body), field_end + 513)):
        header = body[field_end:offset]
        if header and not re.fullmatch(r'[\w\s":-]+', header):
            continue
        # Nonempty quoted text or JSON scalar tokens would be lost data, not
        # structural noise in a key. Never discard them to prefer a later value.
        if any(text.strip(' :') for text in re.findall(r'"([^"\\]*)"', header)):
            continue
        words = re.findall(r'\b\w+\b', header)
        if any(word in {'true', 'false', 'null'} or word[0].isdigit() for word in words):
            continue
        candidate = body[:field_start] + json.dumps(key) + ':' + body[offset:]
        try:
            value = _object_parser(candidate)
            _, value_end = json.JSONDecoder().raw_decode(body, offset)
        except (ValueError, TypeError, RecursionError):
            continue
        marker = 'json-header-location-' + hashlib.sha256(content.encode()).hexdigest()
        located = json.loads(body[:field_start] + json.dumps(key) + ':' + json.dumps(marker) + body[value_end:])
        def paths(node, path=()):
            if node == marker: yield path
            if isinstance(node, dict):
                for name, child in node.items(): yield from paths(child, (*path, name))
            elif isinstance(node, list):
                for number, child in enumerate(node): yield from paths(child, (*path, number))
        owners = list(paths(located))
        if len(owners) != 1:
            continue
        node = schema
        missing = object()
        for part in owners[0]:
            node = _resolved(node, schema)
            if not isinstance(node, dict):
                node = missing; break
            node = node.get('items', missing) if isinstance(part, int) else node.get('properties', {}).get(part, missing)
        if node is missing:
            continue  # Open/undeclared fields cannot prove field ownership.
        matches.append((offset, value_end, candidate, value, owners[0]))
    if len(matches) != 1:
        raise _error('No unique schema-owned field header and intact value',
                     'json_recovery_ambiguous' if matches else 'json_recovery_ineligible')
    offset, value_end, candidate, result, path = matches[0]
    repaired = content[:start] + candidate + content[end:]
    return {'result': result, 'repaired_content': repaired, 'proof': {
        'rule_version': FIELD_HEADER_RULE_VERSION, 'wrapper': wrapper,
        'original_sha256': hashlib.sha256(content.encode()).hexdigest(),
        'repaired_sha256': hashlib.sha256(repaired.encode()).hexdigest(),
        'schema_sha256': hashlib.sha256(json.dumps(schema,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
        'field_path': list(path), 'value_span': [start+offset,start+value_end],
        'value_sha256': hashlib.sha256(body[offset:value_end].encode()).hexdigest(),
        'unconsumed_text': [{'position':'field_header','span':[start+field_start,start+offset],
                             'text':body[field_start:offset]}],
        'offset_unit':'unicode_codepoint','structural_candidates':1,
        'value_constraints_used':False,'field_value_bytes_unchanged':True}}


def _skip_ws(text, pos):
    while pos < len(text) and text[pos] in ' \t\r\n':
        pos += 1
    return pos


def _eval_string_expr(body, pos, max_edits_left):
    """Evaluate bounded JSON string literal ``.replace(old, new)`` and ``+`` expressions."""
    try:
        value, cur = json.decoder.scanstring(body, pos + 1, True)
    except ValueError as error:
        raise _error("Invalid or unclosed JSON string literal") from error
    edits = []
    while True:
        p = _skip_ws(body, cur)
        if body.startswith(".replace", p):
            arg_start = _skip_ws(body, p + len(".replace"))
            if arg_start >= len(body) or body[arg_start] != "(":
                raise _error("Unsupported literal expression after string")
            q = _skip_ws(body, arg_start + 1)
            if q >= len(body) or body[q] != '"':
                raise _error("String replace requires a JSON string target")
            try:
                old, q = json.decoder.scanstring(body, q + 1, True)
            except ValueError as error:
                raise _error("Invalid string replace target") from error
            q = _skip_ws(body, q)
            if q >= len(body) or body[q] != ",":
                raise _error("String replace requires two JSON string arguments")
            q = _skip_ws(body, q + 1)
            if q >= len(body) or body[q] != '"':
                raise _error("String replace requires a JSON string replacement")
            try:
                new, q = json.decoder.scanstring(body, q + 1, True)
            except ValueError as error:
                raise _error("Invalid string replace replacement") from error
            q = _skip_ws(body, q)
            if q >= len(body) or body[q] != ")":
                raise _error("Malformed string replace call")
            if len(edits) + 1 > max_edits_left:
                raise _error("Literal expression edits exceed recovery limit", "json_recovery_resource_limit")
            if not old:
                raise _error("Empty string replace target cannot be recovered")
            if value.count(old) != 1:
                raise _error("String replace target must match exactly once in literal", "json_recovery_ambiguous")
            value = value.replace(old, new, 1)
            edits.append({"kind": "string_replace", "offset": pos, "method_offset": p})
            cur = q + 1
            continue
        if p < len(body) and body[p] == "+":
            q = _skip_ws(body, p + 1)
            if q >= len(body) or body[q] != '"':
                raise _error("String concatenation requires a JSON string operand")
            if len(edits) + 1 > max_edits_left:
                raise _error("Literal expression edits exceed recovery limit", "json_recovery_resource_limit")
            rhs_value, end_pos, rhs_edits = _eval_string_expr(body, q, max_edits_left - len(edits) - 1)
            if len(edits) + 1 + len(rhs_edits) > max_edits_left:
                raise _error("Literal expression edits exceed recovery limit", "json_recovery_resource_limit")
            value = value + rhs_value
            edits.append({"kind": "string_concat", "offset": p})
            edits.extend(rhs_edits)
            cur = end_pos
        break
    return value, cur, edits


def _rewrite_literal_syntax(body):
    """Rewrite deterministic JS/Python string expressions and trailing commas outside strings."""
    out = []
    edits = []
    last_sig = ""
    i = 0
    while i < len(body):
        char = body[i]
        if char == '"':
            val, end_pos, expr_edits = _eval_string_expr(body, i, MAX_LITERAL_EDITS - len(edits))
            if expr_edits:
                out.append(json.dumps(val, ensure_ascii=True))
                edits.extend(expr_edits)
            else:
                out.append(body[i:end_pos])
            last_sig = "value"
            i = end_pos
            continue
        if char in " \t\r\n":
            out.append(char)
            i += 1
            continue
        if char == ",":
            k = _skip_ws(body, i + 1)
            if k < len(body) and body[k] in "}]" and last_sig in ("value", "}", "]"):
                if len(edits) + 1 > MAX_LITERAL_EDITS:
                    raise _error("Literal expression edits exceed recovery limit", "json_recovery_resource_limit")
                edits.append({"kind": "trailing_comma", "offset": i})
                i += 1
                continue
            out.append(char)
            last_sig = ","
            i += 1
            continue
        out.append(char)
        last_sig = char if char in "{[:]}" else "value"
        i += 1
    return "".join(out), edits


def _validate_bounded_text(content, *, message):
    if not isinstance(content, str):
        raise _error(message)
    try:
        original_bytes = content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _error("Captured content is not valid UTF-8") from error
    if not original_bytes or len(original_bytes) > MAX_CONTENT_BYTES:
        raise _error(message + " within content bounds", "json_recovery_resource_limit" if original_bytes else "json_recovery_ineligible")
    return original_bytes


def recover_literal_syntax(content: str) -> dict:
    """Recover deterministic JS/Python literal syntax defects outside JSON strings.

    Handles unambiguous ``.replace(old, new)`` (where ``old`` occurs once),
    literal string concatenation ``"a" + "b"``, and trailing commas before
    ``}``/``]``, while preserving every unmodified string and requiring strict JSON.
    """
    original_bytes = _validate_bounded_text(content, message="Literal syntax recovery requires bounded text")
    start, end, wrapper = _body_span(content)
    body = content[start:end]
    repaired_body, edits = _rewrite_literal_syntax(body)
    if not edits:
        raise _error("No deterministic literal syntax defects found")
    try:
        result = _strict_object(repaired_body)
    except (ValueError, TypeError, RecursionError) as error:
        raise _error("Rewritten literal syntax is not a strict JSON object") from error
    repaired = content[:start] + repaired_body + content[end:]
    encoded = json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {
        "result": result,
        "repaired_content": repaired,
        "proof": {
            "rule_version": LITERAL_SYNTAX_RULE_VERSION,
            "wrapper": wrapper,
            "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
            "repaired_sha256": hashlib.sha256(repaired.encode("utf-8")).hexdigest(),
            "result_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            "edits": [{"kind": e["kind"], "offset": start + e["offset"]} for e in edits],
            "edit_count": len(edits),
            "max_literal_edits": MAX_LITERAL_EDITS,
            "offset_unit": "unicode_codepoint",
            "scientific_content_equal": True,
        },
    }


def _parse_with_duplicates(text, *, schema=None, sink=None):
    """Parse strict JSON object or deterministically collapse identical/empty duplicates."""
    try:
        result = _strict_object(text)
    except ValueError as error:
        if str(error) != "Duplicate JSON object field":
            raise
    else:
        if sink is not None:
            sink["duplicate"] = None
        return result
    try:
        result, repeated = _collapse_identical_tree(text)
    except FrameworkError as error:
        if error.code == "json_recovery_ambiguous" and schema is not None:
            empty = recover_empty_members(text, schema)
            if sink is not None:
                sink["duplicate"] = {"stage": "duplicate_members", "rule_version": EMPTY_RULE_VERSION,
                                     "duplicate_members": empty["proof"]["duplicate_members"]}
            return empty["result"]
        raise
    if sink is not None:
        sink["duplicate"] = {"stage": "duplicate_members", "rule_version": IDENTICAL_RULE_VERSION,
                             "duplicate_members": repeated}
    return result


def recover_composed_syntax(content: str, schema: dict | None = None) -> dict:
    """Safely compose outer fence unwrapping, literal syntax normalization,
    bounded container/header repair, and identical or empty duplicate collapse.

    Preserves strict ambiguity and non-JSON-note rejection invariants across stages.
    """
    original_bytes = _validate_bounded_text(content, message="Composed syntax recovery requires bounded text")
    working = content
    fence_stage = None
    lines = content.splitlines()
    if any(line.lstrip().startswith("```") for line in lines):
        _, fstart, fend, open_fence, notes = _fenced_span(content, require_notes=False)
        working = content[fstart:fend]
        if notes or open_fence:
            fence_stage = {
                "stage": "fenced_object_notes",
                "rule_version": OPEN_FENCED_RULE_VERSION if open_fence else FENCED_RULE_VERSION,
                "body_span": [fstart, fend],
                "unconsumed_text": notes,
            }
    bstart, bend, wrapper = _body_span(working)
    repaired_body, lit_edits = _rewrite_literal_syntax(working[bstart:bend])
    lit_stage = None
    if lit_edits:
        working = working[:bstart] + repaired_body + working[bend:]
        lit_stage = {
            "stage": "literal_syntax",
            "rule_version": LITERAL_SYNTAX_RULE_VERSION,
            "edits": [{"kind": e["kind"], "offset": bstart + e["offset"]} for e in lit_edits],
        }
    sink = {"duplicate": None}
    parser = lambda text: _parse_with_duplicates(text, schema=schema, sink=sink)
    wstart, wend, _ = _body_span(working)
    wbody = working[wstart:wend]
    structural_stage = None
    result = None
    try:
        result = parser(wbody)
    except (ValueError, TypeError, RecursionError, FrameworkError) as direct_err:
        if isinstance(direct_err, FrameworkError) and direct_err.code != "json_recovery_ineligible":
            raise
        repaired_struct = None
        container_err = None
        try:
            repaired_struct = recover_container_syntax(working, _object_parser=parser)
        except FrameworkError as error:
            if error.code == "json_recovery_resource_limit":
                raise
            container_err = error
            contract_failure = None
            if error.code in {"json_recovery_ambiguous", "json_recovery_ineligible"} and schema is not None:
                try:
                    repaired_struct = recover_contract_closure(working, schema, _object_parser=parser)
                except FrameworkError as strict:
                    if strict.code == "json_recovery_resource_limit":
                        raise
                    contract_failure = strict
            if repaired_struct is None and error.code == "json_recovery_ambiguous":
                raise contract_failure or error
            if repaired_struct is None:
                try:
                    repaired_struct = recover_redundant_closures(working, _object_parser=parser)
                except FrameworkError as redundant:
                    if redundant.code != "json_recovery_ineligible":
                        raise
                    if schema is None:
                        raise container_err
                    repaired_struct = recover_field_header(working, schema, _object_parser=parser)
        result = repaired_struct["result"]
        sproof = repaired_struct["proof"]
        structural_stage = {"stage": "structural_syntax", "rule_version": sproof["rule_version"], "proof": sproof}
        if "unconsumed_text" in sproof:
            notes_list = (fence_stage["unconsumed_text"] if fence_stage else []) + sproof["unconsumed_text"]
            if fence_stage:
                fence_stage["unconsumed_text"] = notes_list
            else:
                fence_stage = {"stage": "field_header_notes", "rule_version": sproof["rule_version"],
                               "unconsumed_text": notes_list}
    dup_stage = sink["duplicate"]
    stages = [stage for stage in (fence_stage, lit_stage, structural_stage, dup_stage) if stage is not None]
    if not stages:
        raise _error("Complete strict JSON needs no composed recovery")
    encoded = json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    proof = {
        "rule_version": COMPOSED_RULE_VERSION,
        "wrapper": wrapper,
        "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "result_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "stage_rules": [stage["rule_version"] for stage in stages],
        "stages": stages,
        "scientific_content_equal": True,
    }
    if fence_stage is not None:
        proof["unconsumed_text"] = fence_stage["unconsumed_text"]
    return {"result": result, "proof": proof}
