"""Shared identities for explicit, bounded Proposal response delivery.

This is an internal response protocol, not provider-side JSON Schema. Scientific
artifact versions and their source gates remain independently authoritative.
"""
from copy import deepcopy

VERSION = 'edara.proposal-response-contract/v1'
DIAGNOSTIC = 'edara.proposal-response-diagnostic/v1'
NORMALIZATION = 'edara.proposal-response-normalization/v1'
DELIVERY = 'edara.proposal-response-delivery/v1'
STAGES = {
    'compare_hypotheses': 'comparison',
    'design_method': 'method',
    'design_research_plan': 'plan',
    'review_research_proposal': 'reviewer',
}
MAX_STAGE_REMEDIES = 1


def normalize_response(operation, value):
    """Return a copy and an exact change list; never infer scientific content."""
    result, changes = deepcopy(value), []
    if operation != 'compare_hypotheses' or not isinstance(result, dict):
        return result, changes
    assessments = result.get('assessments')
    if not isinstance(assessments, list):
        return result, changes
    for index, assessment in enumerate(assessments):
        if not isinstance(assessment, dict) or not isinstance(assessment.get('checks'), list):
            continue
        for number, check in enumerate(assessment['checks']):
            if (isinstance(check, dict) and check.get('status') == 'supported'
                    and 'verification' in check and check['verification'] is None):
                changes.append(dict(path=f'/assessments/{index}/checks/{number}/verification',
                    rule='supported_verification_null_to_empty', before=None, after=''))
                check['verification'] = ''
    return result, changes


def _pointer_part(value):
    return str(value).replace('~', '~0').replace('/', '~1')


def _scope_paths(values, *, coupled):
    from .store_v2 import StateStoreError
    if isinstance(values, (str, bytes)):
        raise StateStoreError('Repair scope paths must be a collection of JSON Pointers.')
    paths = set()
    for path in values:
        if not isinstance(path, str):
            raise StateStoreError('Repair scope requires string JSON Pointers.')
        # '/' in a diagnostic denotes the artifact, not authority to rewrite it.
        if path in {'', '/'}:
            if coupled:
                raise StateStoreError('Coupled repair paths must name explicit fields, not the root.')
            continue
        if not path.startswith('/'):
            raise StateStoreError('Repair scope requires absolute JSON Pointers.')
        for component in path[1:].split('/'):
            index = 0
            while index < len(component):
                if component[index] == '~':
                    if index + 1 == len(component) or component[index + 1] not in '01':
                        raise StateStoreError('Repair scope contains an invalid JSON Pointer escape.')
                    index += 1
                index += 1
        paths.add(path)
    return sorted(paths)


def _leaves(value, path):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            yield from _leaves(value[key], path + '/' + _pointer_part(key))
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _leaves(child, path + '/' + str(index))
    else:
        yield path, value  # Empty containers are observable values.


def _response_changes(before, after, path=''):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            child = path + '/' + _pointer_part(key)
            if key not in before:
                for leaf, value in _leaves(after[key], child):
                    yield dict(path=leaf, operation='add', after=deepcopy(value))
            elif key not in after:
                for leaf, value in _leaves(before[key], child):
                    yield dict(path=leaf, operation='remove', before=deepcopy(value))
            else:
                yield from _response_changes(before[key], after[key], child)
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            child = path + '/' + str(index)
            if index >= len(before):
                for leaf, value in _leaves(after[index], child):
                    yield dict(path=leaf, operation='add', after=deepcopy(value))
            elif index >= len(after):
                for leaf, value in _leaves(before[index], child):
                    yield dict(path=leaf, operation='remove', before=deepcopy(value))
            else:
                yield from _response_changes(before[index], after[index], child)
    elif isinstance(before, (dict, list)) or isinstance(after, (dict, list)):
        # Object {'0': value} and array [value] have equal leaf pointers. Record
        # their container type too, then list leaves instead of hiding siblings
        # inside one broad parent replacement.
        yield dict(path=path, operation='container_type', before_type=type(before).__name__,
                   after_type=type(after).__name__)
        for leaf, value in _leaves(before, path):
            yield dict(path=leaf, operation='remove', before=deepcopy(value))
        for leaf, value in _leaves(after, path):
            yield dict(path=leaf, operation='add', after=deepcopy(value))
    elif type(before) is not type(after) or before != after:
        yield dict(path=path, operation='replace', before=deepcopy(before), after=deepcopy(after))


def repair_scope(previous, response, *, diagnostic_paths, coupled_paths=(), operation=None):
    """Report changes outside an explicitly authorized repair without editing it.

    Callers derive diagnostic_paths from the saved common diagnostic and bind
    coupled_paths to explicit scientific feedback. Neither is read from response:
    a model cannot approve its own rewrite. A field permits itself/descendants,
    never siblings sharing a string prefix. Optional normalization only removes
    the existing, separately audited null equivalence from the diff. Missing
    fields are not normalized. Changes are records, not executable JSON Patch.
    """
    allowed = sorted(set(_scope_paths(diagnostic_paths, coupled=False)) |
                     set(_scope_paths(coupled_paths, coupled=True)))
    if operation is not None:
        from .store_v2 import StateStoreError
        if operation not in STAGES:
            raise StateStoreError('Repair scope requires a recognized response operation.')
        previous, _ = normalize_response(operation, previous)
        response, _ = normalize_response(operation, response)
    changes = list(_response_changes(previous, response))
    outside = [deepcopy(row) for row in changes
               if not any(row['path'] == path or row['path'].startswith(path + '/') for path in allowed)]
    return dict(changes=changes, allowed_paths=allowed, out_of_scope=outside)
