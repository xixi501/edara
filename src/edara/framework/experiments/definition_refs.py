"""Exact in-Plan definition moves and one explicit reference representation.

Stored versions keep one literal definition. Consumers validate/read an expanded
view; no prose matching, cross-version lookup or scientific inference occurs.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from ..domain.contracts import FrameworkError
from ..execution.output_contract import strict_equal

REF = '$plan_ref'
SCIENCE_ROOTS = frozenset({'analysis', 'protocol', 'sampling_plan', 'conditions', 'hypothesis',
    'objective', 'alternative_explanations', 'falsification', 'sample_size_rationale', 'randomization',
    'seeds', 'stop_conditions', 'decision_rules', 'limitations', 'validation_independence'})
_PROTOCOL_FIELDS = frozenset({'purpose', 'system', 'user'})
_DEFINITION_ROOTS = frozenset({'analysis','protocol','sampling_plan','seeds','stop_conditions'})


def _fail(message):
    raise FrameworkError('plan_definition_reference_invalid', message)


def _tokens(pointer):
    if not isinstance(pointer, str) or not pointer.startswith('/') or pointer == '/':
        _fail('Use a nonempty local Plan JSON pointer')
    result = []
    for token in pointer[1:].split('/'):
        index = 0
        while index < len(token):
            if token[index] == '~':
                if index + 1 == len(token) or token[index + 1] not in '01':
                    _fail('JSON pointer has an invalid escape')
                index += 1
            index += 1
        result.append(token.replace('~1', '/').replace('~0', '~'))
    if any(token == '' for token in result): _fail('Empty pointer components are not supported')
    return result


def _pointer(tokens):
    return '/' + '/'.join(str(token).replace('~', '~0').replace('/', '~1') for token in tokens)


def _allowed(tokens, *, target=False):
    if not tokens:_fail('Whole-Plan references are forbidden')
    if target and tokens[0] not in _DEFINITION_ROOTS:
        _fail('Definitions must move into their existing authoritative scientific locations')
    if tokens[0] not in SCIENCE_ROOTS:
        if target or tokens[0] != 'resource_requirements' or len(tokens) < 2 or tokens[1] in {'model_api','compute','access'}:
            _fail('Definitions cannot modify identity, authority, resources, data, exposure or requirements')
    if tokens[0] == 'protocol' and (len(tokens) < 3 or tokens[2] not in _PROTOCOL_FIELDS):
        _fail('Protocol node identity, kind, dependencies and execution binding cannot be moved')


def _read(payload, tokens):
    value = payload
    for token in tokens:
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(value, list) and token.isdigit() and str(int(token)) == token and int(token) < len(value):
            value = value[int(token)]
        else:
            _fail('Definition pointer does not exist: ' + _pointer(tokens))
    return value


def _write(payload, tokens, value, *, new=False):
    parent = _read(payload, tokens[:-1]) if len(tokens) > 1 else payload
    last = tokens[-1]
    if isinstance(parent, dict):
        if (last in parent) == new: _fail('Definition move cannot overwrite a destination or invent a use')
        parent[last] = value
    elif isinstance(parent, list):
        if new and (last == '-' or last == str(len(parent))):
            tokens = [*tokens[:-1], str(len(parent))];parent.append(value)
        elif not new and last.isdigit() and str(int(last)) == last and int(last) < len(parent):
            parent[int(last)] = value
        else:
            _fail('Only an existing array item or new tail destination is supported')
    else:
        _fail('Definition destination must have an existing object or array parent')
    return tokens


def _references(value, path=()):
    if isinstance(value, dict):
        if REF in value:
            if set(value) != {REF} or not isinstance(value[REF], str): _fail('Malformed definition reference object')
            yield path, value[REF]
        else:
            for key, child in value.items(): yield from _references(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value): yield from _references(child, (*path, str(index)))


def has_definition_refs(payload):
    return next(_references(payload), None) is not None


def _model_prompt(payload, tokens):
    return (len(tokens) >= 3 and tokens[0] == 'protocol' and tokens[1].isdigit()
            and tokens[2] in {'system','user'}
            and _read(payload, ['protocol', tokens[1]]).get('kind') == 'model')


def resolve_plan_definitions(payload, *, consumer='executor', subject_node_id=None):
    """Return an expanded copy, or only the explicitly selected subject projection."""
    if consumer not in {'executor','reviewer','designer','subject'}: _fail('Unknown definition consumer')
    original = deepcopy(payload)
    def expand(value, path, visiting):
        if isinstance(value, dict) and REF in value:
            if set(value) != {REF}: _fail('A reference cannot also contain a literal definition')
            destination = _tokens(value[REF]);_allowed(list(path));_allowed(destination, target=True)
            if _model_prompt(original, list(path)) and (
                    not _model_prompt(original, destination) or destination[1] != path[1]):
                _fail('Subject prompts cannot reference scoring, answers or another subject node')
            identity = _pointer(destination)
            if identity in visiting: _fail('Definition references contain a cycle')
            return expand(_read(original, destination), tuple(destination), visiting | {identity})
        if isinstance(value, dict):return {key:expand(child,(*path,key),visiting) for key,child in value.items()}
        if isinstance(value, list):return [expand(child,(*path,str(i)),visiting) for i,child in enumerate(value)]
        return deepcopy(value)
    resolved = expand(original, (), set())
    if consumer != 'subject':return resolved
    nodes = [node for node in resolved.get('protocol', []) if node.get('node_id') == subject_node_id and node.get('kind') == 'model']
    if len(nodes) != 1:_fail('Subject projection requires one exact declared model node')
    node = nodes[0]
    return {'node_id':node['node_id'],'system':node.get('system',''),'user':node['user'],
            'data':[deepcopy(item) for item in resolved.get('data',[]) if item.get('consumer') == 'subject']}


def retain_plan_definition_sources(validated, original):
    """Keep validated normal form while restoring program-issued references for storage."""
    result = deepcopy(validated)
    for path, destination in _references(original):_write(result,list(path),{REF:destination})
    resolve_plan_definitions(result)
    return result


def definition_sources(payload):
    resolved = resolve_plan_definitions(payload)
    return [{'use_path':_pointer(path),'definition_path':destination,
             'value_sha256':hashlib.sha256(json.dumps(_read(resolved,_tokens(destination)),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()}
            for path,destination in _references(payload)]


def apply_definition_moves(payload, moves):
    """Only exact existing values may move into vacant scientific locations."""
    result = deepcopy(payload)
    for move in moves:
        if not isinstance(move,dict) or set(move) != {'source','target','uses'} or not isinstance(move['uses'],list):
            _fail('A definition move requires source, target and explicit use positions')
        source = _tokens(move['source']);destination = _tokens(move['target'])
        _allowed(source);_allowed(destination,target=True)
        uses = [source,*[_tokens(pointer) for pointer in move['uses']]]
        if len({_pointer(path) for path in uses}) != len(uses):_fail('Repeated definition use positions')
        for path in uses:
            _allowed(path)
            if path[:len(destination)] == destination or destination[:len(path)] == path:
                _fail('Definition source/use and destination cannot overlap')
        literal = _read(result,source)
        if has_definition_refs(literal):_fail('Move the original literal definition, not an indirect reference')
        for path in uses:
            if not strict_equal(_read(result,path),literal):_fail('Use position differs from the exact source value')
        concrete = _write(result,destination,deepcopy(literal),new=True)
        for path in uses:_write(result,path,{REF:_pointer(concrete)})
    resolve_plan_definitions(result)
    return result
