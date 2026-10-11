"""Frozen API-analysis inputs and deterministic checks of independent results."""
from __future__ import annotations

import math
import json
from collections.abc import Mapping

from edara.errors import ArtifactValidationError
from .store_v2 import ObjectCodec

PLAN_SCHEMA = 'edara.api-analysis-plan/v1'
PLAN_SCHEMA_V2 = 'edara.api-analysis-plan/v2'
MEAN_PARAMETERS = dict(quantity_key='mean', input_field='model_content.judgment',
    aggregation='arithmetic_mean', population='all_observations', missing='reject_invalid',
    analysis_unit='individual_observation', comparison='none', uncertainty='none', quantity_unit='fraction')


class OracleUnavailable(Exception):
    """A scientific plan needs an explicit engineering capability before collection."""

RESULT_SCHEMA = 'edara.api-analysis-result/v1'
IMPLEMENTATION_SCHEMA = 'edara.api-analysis-implementation/v1'
CODE_REVIEW_SCHEMA = 'edara.api-analysis-code-review/v1'
EXECUTION_SCHEMA = 'edara.api-analysis-execution/v1'
VERIFICATION_SCHEMA = 'edara.api-analysis-verification/v1'
REVIEW_SCHEMA = 'edara.api-analysis-review/v1'
MANIFEST_SCHEMA = 'edara.api-analysis-input/v1'
ORACLE_REGISTRY_SCHEMA = 'edara.api-analysis-oracle-registry/v1'
ORACLE_REGISTRY_ID = 'mean-judgment-v1'


def oracle_capability(plan):
    """Describe the fixed oracle coverage without changing the scientific plan."""
    plan = validate_plan(plan)
    registry_id = plan.get('oracle_registry_id')
    keys = sorted(item['key'] for item in plan['critical_quantities'])
    from . import probability_analysis, probability_analysis_v2
    if registry_id == probability_analysis_v2.REGISTRY_ID:
        reason = None
        try:
            probability_analysis_v2.validate(plan.get('oracle_parameters'), plan['critical_quantities'])
        except (ArtifactValidationError, ValueError, TypeError, KeyError):
            reason = 'unsupported_probability_definition'
        return dict(supported=reason is None, registry_id=registry_id,
            supported_registry_ids=[probability_analysis_v2.REGISTRY_ID], required_quantity_keys=keys, reason=reason)
    if registry_id == probability_analysis.REGISTRY_ID:
        reason = None
        try:
            probability_analysis.validate(plan.get('oracle_parameters'), plan['critical_quantities'])
        except (ArtifactValidationError, ValueError, TypeError, KeyError):
            reason = 'unsupported_probability_definition'
        return dict(supported=reason is None, registry_id=registry_id,
            supported_registry_ids=[probability_analysis.REGISTRY_ID],required_quantity_keys=keys,reason=reason)
    if registry_id is None:
        reason = 'missing_oracle_registry'
    elif registry_id != ORACLE_REGISTRY_ID:
        reason = 'unsupported_oracle_registry'
    elif keys != ['mean'] or len(plan['critical_quantities']) != 1:
        reason = 'unsupported_quantity_shape'
    elif plan['schema_version'] == PLAN_SCHEMA_V2 and (plan['oracle_parameters'] != MEAN_PARAMETERS
            or plan['critical_quantities'][0]['unit'] != MEAN_PARAMETERS['quantity_unit']):
        reason = 'unsupported_metric_definition'
    else:
        reason = None
    return {
        'supported': reason is None,
        'registry_id': registry_id,
        'supported_registry_ids': [ORACLE_REGISTRY_ID],
        'required_quantity_keys': keys,
        'reason': reason,
    }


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


def model_visible_plan(plan):
    """Remove harness answers from every implementation-facing plan copy."""
    visible = dict(plan)
    cases = []
    for case in plan.get('external_validation_cases', ()):
        visible_case = {
            'name': case['name'],
            'observations': [dict(row) for row in case['observations']],
        }
        if plan['schema_version'] == PLAN_SCHEMA:
            visible_case['expected'] = 'harness-owned; withheld from the implementation model'
        cases.append(visible_case)
    if cases:
        visible['external_validation_cases'] = cases
    return visible


def fixed_oracle_registry(plan):
    """Generate the small fixed reference registry used by active W10 plans."""
    plan = validate_plan(plan)
    capability = oracle_capability(plan)
    if not capability['supported']:
        raise ArtifactValidationError(
            'Oracle capability gap: ' + str(capability['reason'])
        )
    from . import probability_analysis, probability_analysis_v2
    if plan.get('oracle_registry_id') == probability_analysis_v2.REGISTRY_ID:
        return probability_analysis_v2.registry(plan)
    if plan.get('oracle_registry_id') == probability_analysis.REGISTRY_ID:
        return probability_analysis.registry(plan)
    quantity = plan['critical_quantities'][0]
    cases = []
    requested_cases = list(plan.get('external_validation_cases', ()))
    if plan['schema_version'] == PLAN_SCHEMA_V2:
        requested_cases = [dict(name='harness-unequal-mean', observations=[{'model_content': '{"judgment": 0.2}'}, {'model_content': '{"judgment": 0.8}'}]),
            dict(name='harness-unequal-count', observations=[{'model_content': '{"judgment": 0.1}'}, {'model_content': '{"judgment": 0.3}'}, {'model_content': '{"judgment": 0.8}'}]),
            *[dict(case, name='requested-' + case['name']) for case in requested_cases]]
    for case in requested_cases:
        values = []
        for row in case['observations']:
            try:
                payload = json.loads(row['model_content'])
                value = payload['judgment']
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise ArtifactValidationError('Fixed oracle observations lack a numeric judgment.') from error
            if not _number(value):
                raise ArtifactValidationError('Fixed oracle observations must contain finite judgments.')
            values.append(value)
        expected = dict(schema_version=RESULT_SCHEMA, quantities=[dict(
            key='mean', value=None if not values else sum(values) / len(values),
            unit=quantity['unit'], n=len(values),
            missing_reason='No judgment observations.' if not values else None)], limitations=[])
        cases.append(dict(name=case['name'], observations=[dict(row) for row in case['observations']], expected=expected))
    body = dict(schema_version=ORACLE_REGISTRY_SCHEMA, registry_id=ORACLE_REGISTRY_ID,
                version=1, source='edara.api-analysis.reference-oracle.mean.v1',
                generated_at='2026-09-25T00:00:00Z',
                analysis_plan_sha256=_sha256_json(plan), cases=cases)
    return {**body, 'registry_sha256': _sha256_json(body)}


def _sha256_json(value):
    from .contracts import canonical_json_bytes
    import hashlib
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def validation_cases(plan, registry=None):
    if registry is None:
        if plan['schema_version'] == PLAN_SCHEMA_V2:
            return fixed_oracle_registry(plan)['cases']
        return list(plan.get('external_validation_cases', ()))
    validate_oracle_registry(registry)
    if registry.get('analysis_plan_sha256') != _sha256_json(plan):
        raise ArtifactValidationError('Oracle registry belongs to another analysis plan.')
    return list(registry['cases'])


def validate_oracle_registry(value):
    fields = {'registry_id', 'version', 'source', 'generated_at',
              'analysis_plan_sha256', 'cases', 'registry_sha256'}
    _fields(value, fields, ORACLE_REGISTRY_SCHEMA)
    from .probability_analysis import REGISTRY_ID
    from .probability_analysis_v2 import REGISTRY_ID as REGISTRY_V2
    versions = {ORACLE_REGISTRY_ID: 1, REGISTRY_ID: 1, REGISTRY_V2: 2}
    if value['registry_id'] not in versions or value['version'] != versions[value['registry_id']]:
        raise ArtifactValidationError('Oracle registry identity differs.')
    _text(value['source'], 'Oracle registry source')
    _text(value['generated_at'], 'Oracle registry generation time')
    _sha(value['analysis_plan_sha256'])
    if not isinstance(value['cases'], list) or not value['cases']:
        raise ArtifactValidationError('Oracle registry has no cases.')
    for case in value['cases']:
        if not isinstance(case, Mapping) or set(case) != {'name', 'observations', 'expected'}:
            raise ArtifactValidationError('Oracle registry case fields differ.')
        _text(case['name'], 'Oracle registry case name')
        if not isinstance(case['observations'], list) or not case['observations']:
            raise ArtifactValidationError('Oracle registry observations are invalid.')
        validate_result(case['expected'])
    _sha(value['registry_sha256'])
    body = {key: value[key] for key in fields if key != 'registry_sha256'}
    body['schema_version'] = ORACLE_REGISTRY_SCHEMA
    if value['registry_sha256'] != _sha256_json(body):
        raise ArtifactValidationError('Oracle registry hash differs.')
    return dict(value)


def validate_plan(value):
    base_fields = {'question', 'unit_of_analysis', 'metrics', 'comparisons',
                   'uncertainty', 'missing_data_rule', 'critical_quantities'}
    allowed_fields = (base_fields | {'schema_version'},
                      base_fields | {'schema_version', 'external_validation_cases'},
                      base_fields | {'schema_version', 'external_validation_cases', 'oracle_registry_id'})
    native = isinstance(value, Mapping) and value.get('schema_version') == PLAN_SCHEMA_V2
    if native:
        allowed_fields = (base_fields | {'schema_version', 'external_validation_cases', 'oracle_registry_id', 'oracle_parameters'},)
    if not isinstance(value, Mapping) or not any(set(value) == fields for fields in allowed_fields):
        raise ArtifactValidationError(f'{PLAN_SCHEMA} fields differ.')
    if value['schema_version'] not in {PLAN_SCHEMA, PLAN_SCHEMA_V2}:
        raise ArtifactValidationError(f'Expected {PLAN_SCHEMA}.')
    if native:
        if not isinstance(value['oracle_parameters'], dict):
            raise ArtifactValidationError('Analysis oracle parameters must be explicit structured definitions.')
        _sha256_json(value['oracle_parameters'])
    if 'oracle_registry_id' in value:
        _text(value['oracle_registry_id'], 'Analysis oracle registry')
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
    cases = value.get('external_validation_cases')
    if cases is None:
        # Historical v1 proposal artifacts remain readable; active analysis execution
        # rejects a plan without the harness-owned cases before any code runs.
        return dict(value)
    if not isinstance(cases, list) or (not cases and not native):
        raise ArtifactValidationError('Analysis requires harness-owned external validation cases.')
    names = []
    for case in cases:
        expected_fields = {'name', 'observations'} if native else {'name', 'observations', 'expected'}
        if not isinstance(case, Mapping) or set(case) != expected_fields:
            raise ArtifactValidationError('External validation case fields differ.')
        names.append(_text(case['name'], 'External validation case name'))
        observations = case['observations']
        if not isinstance(observations, list) or not observations:
            raise ArtifactValidationError('External validation case needs observations.')
        for row in observations:
            if not isinstance(row, Mapping):
                raise ArtifactValidationError('External validation observations must be objects.')
        if native:
            continue
        expected = validate_result(case['expected'])
        expected_by_key = {item['key']: item for item in expected['quantities']}
        if set(expected_by_key) != set(keys):
            raise ArtifactValidationError('External validation expected quantities differ from the plan.')
        for rule in quantities:
            item = expected_by_key[rule['key']]
            if item['unit'] != rule['unit']:
                raise ArtifactValidationError('External validation quantity unit differs from the plan.')
    if len(names) != len(set(names)):
        raise ArtifactValidationError('External validation case names must be unique.')
    return dict(value)


def external_validation_manifests(plan, registry=None):
    """Build immutable harness inputs; reviewer supplied ``known_cases`` are never used."""
    plan = validate_plan(plan)
    cases = validation_cases(plan, registry)
    if not cases:
        raise ArtifactValidationError('Active analysis requires harness-owned external validation cases.')
    return [dict(schema_version=MANIFEST_SCHEMA, analysis_plan=model_visible_plan(plan),
                 collection_sha256='0' * 64, collection={}, observations=[dict(row) for row in case['observations']])
            for case in cases]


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
    return dict(schema_version=MANIFEST_SCHEMA, analysis_plan=model_visible_plan(validate_plan(plan)),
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
    if value['accepted'] and value['issues']:
        raise ArtifactValidationError('Accepted code requires no unresolved issues.')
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
    fields = {'analysis_plan_sha256', 'collection_sha256', 'implementation_sha256',
              'code_review_sha256', 'manifest_sha256', 'environment_image', 'known_case_checks',
              'operation_sha256', 'result', 'passed'}
    if not isinstance(value, Mapping) or set(value) not in (
            fields | {'schema_version'}, fields | {'schema_version', 'oracle_registry_sha256'}):
        raise ArtifactValidationError(f'{EXECUTION_SCHEMA} fields differ.')
    if value['schema_version'] != EXECUTION_SCHEMA:
        raise ArtifactValidationError(f'Expected {EXECUTION_SCHEMA}.')
    for key in ('analysis_plan_sha256', 'collection_sha256', 'implementation_sha256',
                'code_review_sha256', 'manifest_sha256', 'operation_sha256'):
        _sha(value[key])
    if 'oracle_registry_sha256' in value:
        _sha(value['oracle_registry_sha256'])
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


VALIDATORS = {PLAN_SCHEMA: validate_plan, PLAN_SCHEMA_V2: validate_plan, RESULT_SCHEMA: validate_result,
    IMPLEMENTATION_SCHEMA: validate_implementation, CODE_REVIEW_SCHEMA: validate_code_review,
    EXECUTION_SCHEMA: validate_execution, VERIFICATION_SCHEMA: validate_verification,
    REVIEW_SCHEMA: validate_review, ORACLE_REGISTRY_SCHEMA: validate_oracle_registry}
CODECS = tuple(ObjectCodec('research_artifact', schema, validator, 'artifact_json')
               for schema, validator in VALIDATORS.items())
