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

# Prospective execution protocol. The scientific response schema above remains
# v1; saved delivery/v1 requests retain their original one-remedy semantics.
DELIVERY_V2 = 'edara.proposal-response-delivery/v2'
DELIVERY_V3 = 'edara.proposal-response-delivery/v3'
REQUEST_REPRESENTATION = 'proposal-response-request/v2'
TASK_VERSION = 'edara.proposal-response-task/v1'
TASK_IDS = ('full', 'h1', 'h2', 'joint')
ASSESSMENT = 'edara.proposal-candidate-assessment/v1'
STAGE_REMEDIES = dict(comparison=7, method=1, plan=1, reviewer=1)
MAX_TOTAL_REMEDIES = 10


def delivery_version(view):
    """Select future delivery from explicit configuration or resume authority."""
    from .resume_state import current
    from .model_capacity import maximum_profile
    from .store_v2 import StateStoreError, digest
    binding = current(view)
    profile = maximum_profile(view)
    if binding is not None and binding.get('schema_version') == 'edara.resume-implementation/v4':
        if (binding.get('proposal_response_delivery') != DELIVERY_V3 or profile is None
                or binding.get('capacity_profile') != profile
                or binding.get('capacity_profile_sha256') != digest(profile)):
            raise StateStoreError('Maximum response delivery differs from its explicit capacity binding.')
        return DELIVERY_V3
    if profile is not None:
        return DELIVERY_V3  # maximum_profile validates the explicit new-run opt-in.
    if (binding is not None and binding.get('schema_version') == 'edara.resume-implementation/v3'
            and binding.get('proposal_response_delivery') == DELIVERY_V2):
        return DELIVERY_V2
    return DELIVERY


def recovery_enabled(view):
    """Require an explicit prospective binding, never infer from missing fields."""
    return delivery_version(view) in {DELIVERY_V2, DELIVERY_V3}


def make_response_task(*, package_id, task_id, attempt, hypothesis_set_sha256,
                       candidate_sha256=None, dependency_refs=()):
    task = dict(schema_version=TASK_VERSION, package_id=package_id, task_id=task_id,
        attempt=attempt, hypothesis_set_sha256=hypothesis_set_sha256,
        candidate_sha256=candidate_sha256, dependency_refs=list(dependency_refs))
    validate_response_task(task)
    return task


def validate_response_task(task):
    """Check representation only; the native consumer binds scientific sources."""
    from .store_v2 import StateStoreError
    fields = {'schema_version', 'package_id', 'task_id', 'attempt',
              'hypothesis_set_sha256', 'candidate_sha256', 'dependency_refs'}
    def sha(value):
        return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)
    if (not isinstance(task, dict) or set(task) != fields or task['schema_version'] != TASK_VERSION
            or task['task_id'] not in TASK_IDS or type(task['attempt']) is not int
            or task['attempt'] not in (0, 1) or not sha(task['package_id'])
            or not sha(task['hypothesis_set_sha256'])
            or (task['task_id'] in ('h1', 'h2') and not sha(task['candidate_sha256']))
            or (task['task_id'] in ('full', 'joint') and task['candidate_sha256'] is not None)
            or not isinstance(task['dependency_refs'], list)):
        raise StateStoreError('Invalid fixed comparison task binding.')
    return task


def classify_delivery(raw, *, uncertain=False):
    """Classify provider delivery, without treating reasoning as science output."""
    if uncertain:
        return dict(kind='send_uncertain', reasoning_tokens=None)
    choices = raw.get('choices') if isinstance(raw, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else {}
    message = choice.get('message') or {}
    content = message.get('content')
    has_text = isinstance(content, str) and bool(content.strip())
    usage = raw.get('usage', {}) if isinstance(raw, dict) else {}
    details = usage.get('completion_tokens_details') or {}
    reasoning = details.get('reasoning_tokens')
    if type(reasoning) is not int or reasoning < 0:
        reasoning = None
    if choice.get('finish_reason') == 'length':
        kind = 'text_truncated' if has_text else 'reasoning_only_truncated' if (
            reasoning is not None and reasoning > 0 or message.get('reasoning_content')) else 'empty_truncated'
    else:
        kind = 'complete' if has_text else 'final_missing'
    return dict(kind=kind, reasoning_tokens=reasoning)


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
