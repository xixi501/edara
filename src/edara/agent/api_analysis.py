"""Frozen API-analysis inputs and deterministic checks of independent results."""
from __future__ import annotations

import math
from collections.abc import Mapping

from edara.errors import ArtifactValidationError
from .store_v2 import ObjectCodec

PLAN_SCHEMA = 'edara.api-analysis-plan/v1'
RESULT_SCHEMA = 'edara.api-analysis-result/v1'
IMPLEMENTATION_SCHEMA = 'edara.api-analysis-implementation/v1'
CODE_REVIEW_SCHEMA = 'edara.api-analysis-code-review/v1'
EXECUTION_SCHEMA = 'edara.api-analysis-execution/v1'
VERIFICATION_SCHEMA = 'edara.api-analysis-verification/v1'
REVIEW_SCHEMA = 'edara.api-analysis-review/v1'
MANIFEST_SCHEMA = 'edara.api-analysis-input/v1'


def _fields(value, fields, schema):
    if not isinstance(value, Mapping) or set(value) != set(fields) | {'schema_version'}:
        raise ArtifactValidationError(f'{schema} fields differ.')
    if value['schema_version'] != schema:
        raise ArtifactValidationError(f'Expected {schema}.')


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ArtifactValidationError(f'{label} must be nonempty text.')
    return value


def _sha(value):
    if not isinstance(value, str) or len(value) != 64 or set(value) - set('0123456789abcdef'):
        raise ArtifactValidationError('Expected a content sha256.')
    return value


def _number(value):
    return type(value) in {int, float} and math.isfinite(value)


def validate_plan(value):
    _fields(value, {'question', 'unit_of_analysis', 'metrics', 'comparisons',
                    'uncertainty', 'missing_data_rule', 'critical_quantities'}, PLAN_SCHEMA)
    for name in ('question', 'unit_of_analysis', 'metrics', 'comparisons', 'uncertainty', 'missing_data_rule'):
        _text(value[name], name)
    quantities = value['critical_quantities']
    if not isinstance(quantities, list) or not quantities:
        raise ArtifactValidationError('Analysis requires frozen critical quantities.')
    keys = []
    for item in quantities:
        if not isinstance(item, Mapping) or set(item) != {
                'key', 'definition', 'unit', 'absolute_tolerance', 'relative_tolerance'}:
            raise ArtifactValidationError('Critical quantity fields differ.')
        keys.append(_text(item['key'], 'Quantity key'))
        _text(item['definition'], 'Quantity definition')
        _text(item['unit'], 'Quantity unit')
        for name in ('absolute_tolerance', 'relative_tolerance'):
            if not _number(item[name]) or item[name] < 0:
                raise ArtifactValidationError('Comparison tolerances must be finite and nonnegative.')
    if len(keys) != len(set(keys)):
        raise ArtifactValidationError('Critical quantity keys must be unique.')
    return dict(value)


def validate_result(value):
    _fields(value, {'quantities', 'limitations'}, RESULT_SCHEMA)
    if not isinstance(value['quantities'], list) or not value['quantities']:
        raise ArtifactValidationError('Analysis must report quantities or explicit missing values.')
    keys = []
    for item in value['quantities']:
        if not isinstance(item, Mapping) or set(item) != {'key', 'value', 'unit', 'n', 'missing_reason'}:
            raise ArtifactValidationError('Analysis quantity fields differ.')
        keys.append(_text(item['key'], 'Result key'))
        _text(item['unit'], 'Result unit')
        if type(item['n']) is not int or item['n'] < 0:
            raise ArtifactValidationError('Result sample size must be a nonnegative integer.')
        if item['value'] is None:
            _text(item['missing_reason'], 'Missing-data reason')
        elif not _number(item['value']) or item['n'] == 0 or item['missing_reason'] is not None:
            raise ArtifactValidationError('Observed quantities need finite values and a nonzero sample size.')
    if len(keys) != len(set(keys)):
        raise ArtifactValidationError('Result keys must be unique.')
    if not isinstance(value['limitations'], list):
        raise ArtifactValidationError('Analysis limitations must be a list.')
    for item in value['limitations']:
        _text(item, 'Analysis limitation')
    return dict(value)


def compare_results(plan, primary, independent, *, known_case=False):
    """Compare every preregistered scalar, including interval endpoints."""
    plan = validate_plan(plan)
    left = {item['key']: item for item in validate_result(primary)['quantities']}
    right = {item['key']: item for item in validate_result(independent)['quantities']}
    checks = []
    for rule in plan['critical_quantities']:
        a, b = left.get(rule['key']), right.get(rule['key'])
        reason = None
        if a is None or b is None:
            reason = 'missing_quantity'
        elif a['unit'] != rule['unit'] or b['unit'] != rule['unit']:
            reason = 'unit_mismatch'
        elif a['n'] != b['n']:
            reason = 'sample_size_mismatch'
        elif a['value'] is None or b['value'] is None:
            if not (known_case and a['value'] is None and b['value'] is None):
                reason = 'missing_data'
        elif not math.isclose(a['value'], b['value'], rel_tol=rule['relative_tolerance'],
                              abs_tol=rule['absolute_tolerance']):
            reason = 'value_mismatch'
        checks.append(dict(key=rule['key'], passed=reason is None, reason=reason))
    return {'passed': all(item['passed'] for item in checks), 'checks': checks}


def input_manifest(workspace, collection_sha256, plan):
    from .subject_api import validate_subject_collection, validate_collection_response
    collection = validate_subject_collection(workspace.read_json(collection_sha256))
    rows = []
    for item in collection['responses']:
        if item['status'] == 'blocked':
            rows.append({**dict(item), 'response': None, 'provider_raw': None, 'model_content': None})
            continue
        response = validate_collection_response(workspace.read_json(item['response_sha256']))
        for field in ('request_sha256', 'provider_raw_sha256', 'model_content_sha256', 'status'):
            if item[field] != response[field]:
                raise ArtifactValidationError('Collection observation differs from its saved response.')
        raw_sha = response['provider_raw_sha256']
        content_sha = response['model_content_sha256']
        rows.append({**dict(item), 'response': response,
            'provider_raw': None if raw_sha is None else workspace.read_bytes(raw_sha, suffix='experiment').decode('utf-8'),
            'model_content': None if content_sha is None else workspace.read_bytes(content_sha, suffix='experiment').decode('utf-8')})
    return dict(schema_version=MANIFEST_SCHEMA, analysis_plan=validate_plan(plan),
        collection_sha256=_sha(collection_sha256), collection=collection, observations=rows)


def validate_collection_binding(card, collection, collection_card):
    from .proposal_contracts import validate_complete_execution_card
    from .contracts import canonical_json_bytes
    import hashlib

    card = validate_complete_execution_card(card)
    original = validate_complete_execution_card(collection_card)
    if hashlib.sha256(canonical_json_bytes(original)).hexdigest() != collection['execution_card_sha256']:
        raise ArtifactValidationError('Analysis collection differs from its original execution card.')
    if (card.get('execution_target') != 'subject_api'
            or original.get('execution_target') != 'subject_api'
            or card['subject_api'] != original['subject_api']):
        raise ArtifactValidationError('Analysis cannot reuse data from different collection conditions.')
    return original


def record(schema, **body):
    return dict(schema_version=schema, **body)


def validate_implementation(value):
    _fields(value, {'analysis_plan_sha256', 'code_sha256', 'role', 'model_identity', 'receipt_sha256'}, IMPLEMENTATION_SCHEMA)
    for key in ('analysis_plan_sha256', 'code_sha256', 'receipt_sha256'):
        _sha(value[key])
    if value['role'] not in {'primary', 'independent'} or not isinstance(value['model_identity'], Mapping):
        raise ArtifactValidationError('Analysis implementation identity is invalid.')
    return dict(value)


def validate_code_review(value):
    _fields(value, {'analysis_plan_sha256', 'implementation_sha256', 'accepted', 'issues',
                    'known_cases', 'reviewer_identity', 'receipt_sha256'}, CODE_REVIEW_SCHEMA)
    for key in ('analysis_plan_sha256', 'implementation_sha256', 'receipt_sha256'):
        _sha(value[key])
    if (type(value['accepted']) is not bool or not isinstance(value['issues'], list)
            or not isinstance(value['known_cases'], list)):
        raise ArtifactValidationError('Code review verdict is invalid.')
    for issue in value['issues']:
        _text(issue, 'Code review issue')
    if value['accepted'] and (value['issues'] or not value['known_cases']):
        raise ArtifactValidationError('Accepted code requires known-answer cases and no unresolved issues.')
    for case in value['known_cases']:
        if not isinstance(case, Mapping) or set(case) != {'name', 'input', 'expected'}:
            raise ArtifactValidationError('Known-answer case fields differ.')
        _text(case['name'], 'Known-answer case name')
        if not isinstance(case['input'], Mapping):
            raise ArtifactValidationError('Known-answer input must be a manifest object.')
        validate_result(case['expected'])
    if len({case['name'] for case in value['known_cases']}) != len(value['known_cases']):
        raise ArtifactValidationError('Known-answer case names must be unique.')
    return dict(value)


def validate_execution(value):
    _fields(value, {'analysis_plan_sha256', 'collection_sha256', 'implementation_sha256',
                    'code_review_sha256', 'manifest_sha256', 'environment_image', 'known_case_checks',
                    'operation_sha256', 'result', 'passed'}, EXECUTION_SCHEMA)
    for key in ('analysis_plan_sha256', 'collection_sha256', 'implementation_sha256',
                'code_review_sha256', 'manifest_sha256', 'operation_sha256'):
        _sha(value[key])
    if type(value['passed']) is not bool or not isinstance(value['known_case_checks'], list):
        raise ArtifactValidationError('Analysis execution checks differ.')
    for check in value['known_case_checks']:
        if not isinstance(check, Mapping) or set(check) != {'name', 'operation_sha256', 'passed', 'checks'}:
            raise ArtifactValidationError('Known-answer execution check fields differ.')
        _text(check['name'], 'Known-answer execution name')
        _sha(check['operation_sha256'])
        _validate_checks(check, allow_empty=True)
    if value['result'] is not None:
        validate_result(value['result'])
    if value['passed'] and (value['result'] is None or not value['known_case_checks']
            or not all(item.get('passed') is True for item in value['known_case_checks'])):
        raise ArtifactValidationError('Analysis cannot pass without its known answers and result.')
    _text(value['environment_image'], 'Frozen analysis image')
    return dict(value)


def validate_verification(value):
    _fields(value, {'analysis_plan_sha256', 'primary_execution_sha256',
                    'independent_execution_sha256', 'passed', 'checks'}, VERIFICATION_SCHEMA)
    for key in ('analysis_plan_sha256', 'primary_execution_sha256', 'independent_execution_sha256'):
        _sha(value[key])
    _validate_checks(value)
    return dict(value)


def _validate_checks(value, *, allow_empty=False):
    if type(value['passed']) is not bool or not isinstance(value['checks'], list):
        raise ArtifactValidationError('Verification requires explicit checks.')
    checks = value['checks']
    if not checks:
        if allow_empty and value['passed'] is False:
            return
        raise ArtifactValidationError('Verification cannot pass without checks.')
    keys = []
    for check in checks:
        if not isinstance(check, Mapping) or set(check) != {'key', 'passed', 'reason'}:
            raise ArtifactValidationError('Verification check fields differ.')
        keys.append(_text(check['key'], 'Verification key'))
        if type(check['passed']) is not bool or check['passed'] != (check['reason'] is None):
            raise ArtifactValidationError('Verification check status differs from its reason.')
        if check['reason'] is not None:
            _text(check['reason'], 'Verification failure reason')
    if len(keys) != len(set(keys)) or value['passed'] != all(check['passed'] for check in checks):
        raise ArtifactValidationError('Verification status differs from its distinct checks.')


def validate_review(value):
    _fields(value, {'analysis_plan_sha256', 'collection_sha256', 'execution_card_sha256',
                    'primary_execution_sha256', 'verification_sha256', 'scientifically_valid',
                    'outcome', 'conclusions', 'limitations', 'issues', 'reviewer_identity',
                    'receipt_sha256'}, REVIEW_SCHEMA)
    for key in ('analysis_plan_sha256', 'collection_sha256', 'execution_card_sha256',
                'primary_execution_sha256', 'verification_sha256', 'receipt_sha256'):
        _sha(value[key])
    if type(value['scientifically_valid']) is not bool or value['outcome'] not in {'positive', 'negative', 'inconclusive'}:
        raise ArtifactValidationError('Scientific result review status differs.')
    for key in ('conclusions', 'limitations', 'issues'):
        if not isinstance(value[key], list):
            raise ArtifactValidationError(f'Result review {key} must be a list.')
        for item in value[key]:
            _text(item, key)
    if value['scientifically_valid'] and value['issues']:
        raise ArtifactValidationError('Scientifically valid results cannot have unresolved issues.')
    return dict(value)


VALIDATORS = {PLAN_SCHEMA: validate_plan, RESULT_SCHEMA: validate_result,
    IMPLEMENTATION_SCHEMA: validate_implementation, CODE_REVIEW_SCHEMA: validate_code_review,
    EXECUTION_SCHEMA: validate_execution, VERIFICATION_SCHEMA: validate_verification,
    REVIEW_SCHEMA: validate_review}
CODECS = tuple(ObjectCodec('research_artifact', schema, validator, 'artifact_json')
               for schema, validator in VALIDATORS.items())
