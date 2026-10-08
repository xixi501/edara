"""Lossless request references, independent of retrieval indexes or models."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .store_v2 import StateStoreError, canonical_bytes

FORMAT = 'edara.context-references/v1'
UTF8_FORMAT = 'edara.context-references/v2'
WIRE_ENCODING = 'utf8-min/v1'
LITERAL_WIRE = 'utf8-json/v1'


def reference_body(body):
    counts = Counter()

    def visit(value):
        if isinstance(value, str) and len(value) >= 80:
            counts[value] += 1
        elif isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(body)
    values = sorted(text for text, count in counts.items() if count > 1)
    indices = {text: i for i, text in enumerate(values)}
    references = []

    def encode(value, path):
        if isinstance(value, str) and value in indices:
            references.append([path, indices[value]])
            return None
        if isinstance(value, dict):
            return {key: encode(child, [*path, key]) for key, child in value.items()}
        if isinstance(value, list):
            return [encode(child, [*path, i]) for i, child in enumerate(value)]
        return value

    encoded = encode(body, [])
    return dict(format=FORMAT, instruction='Replace each null at the listed path with values[index]. '
        'All references retain the complete original text.', values=values,
        references=references, body=encoded)


def expand_body(value):
    from .context_structured_encoding import FORMAT as STRUCTURED, expand
    if isinstance(value,dict) and value.get('format')==STRUCTURED:
        return expand(value)
    if not isinstance(value, dict) or value.get('format') not in {FORMAT, UTF8_FORMAT}:
        raise StateStoreError('Context reference encoding is invalid.')
    if set(value) != {'format', 'instruction', 'values', 'references', 'body'}:
        raise StateStoreError('Context reference fields differ.')
    if (not isinstance(value['values'], list) or any(not isinstance(v, str) for v in value['values'])
            or not isinstance(value['references'], list)):
        raise StateStoreError('Context reference table is invalid.')
    body, seen = deepcopy(value['body']), set()
    for row in value['references']:
        if (not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], list)
                or not row[0] or type(row[1]) is not int or not 0 <= row[1] < len(value['values'])
                or any(type(key) not in (str, int) for key in row[0])):
            raise StateStoreError('Context reference path or index is invalid.')
        path, index = row
        if tuple(path) in seen:
            raise StateStoreError('Context reference path is repeated.')
        seen.add(tuple(path))
        parent = body
        try:
            for key in path[:-1]:
                parent = parent[key]
            key = path[-1]
            if parent[key] is not None:
                raise StateStoreError('Context reference does not replace a null slot.')
            parent[key] = value['values'][index]
        except (KeyError, IndexError, TypeError) as error:
            raise StateStoreError('Context reference path is unavailable.') from error
    expected = reference_body(body)
    expected['format'] = value['format']
    if expected != value:
        raise StateStoreError('Context references are not the canonical lossless representation.')
    return body


def render_body(body, *, references=False):
    return canonical_bytes(reference_body(body) if references else body).decode()


def render_wire_body(body, *, encoding=WIRE_ENCODING):
    """Choose the smallest complete UTF-8 representation, without summarizing."""
    from .contracts import canonical_json_bytes
    direct = canonical_json_bytes(body).decode().strip()
    if encoding == LITERAL_WIRE:
        return direct, False
    table = reference_body(body)
    table['format'] = UTF8_FORMAT
    referenced = canonical_json_bytes(table).decode().strip()
    best = ((referenced, True) if len(referenced.encode('utf-8')) < len(direct.encode('utf-8')) else (direct, False))
    from .context_structured_encoding import WIRE_ENCODING as STRUCTURED, render
    if encoding == STRUCTURED:
        packed = render(body)
        if len(packed.encode('utf-8')) < len(best[0].encode('utf-8')):
            return packed, True
    elif encoding != WIRE_ENCODING:
        raise StateStoreError('Unsupported context wire algorithm.')
    return best


def capsule_body(capsule):
    import json
    body = json.loads(capsule['messages'][1]['content'])
    # Model requests retain the actual messages, but not capsule-only metadata.
    # Their reference envelope must decode identically during receipt auditing.
    return expand_body(body) if (capsule.get('query_encoding') == 'references'
                                or body.get('format') in {FORMAT, UTF8_FORMAT, 'edara.context-structured/v1'}) else body


def prompt_matches(capsule, prompt):
    """JSON whitespace is representation; list order and scalar types are data."""
    from .research_memory import context_query
    import json
    actual = context_query(capsule)
    if actual == prompt:
        return True
    if capsule.get('query_encoding') not in {'json', 'references'}:
        return False
    try:
        # Comparing canonical bytes distinguishes true from 1 and 1 from 1.0.
        return canonical_bytes(json.loads(actual)) == canonical_bytes(json.loads(prompt))
    except (ValueError, TypeError):
        return False
