"""Reviewed measurement contracts and deterministic comparisons of isolated checks.

This module never evaluates formulas or executes generated Python. Mathematical
recomputation belongs to a separately reviewed, isolated verification operation.
"""
from __future__ import annotations

import csv
import io
import json
import math
from collections import Counter
from itertools import product
from typing import Mapping

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .experiment_cycle import _sha, _text, _string_list, _utc, _content_id
from .store_v2 import ObjectCodec, StateRef


PLAN_SCHEMA = 'edara.experiment-measurement-plan/v2'
LEGACY_PLAN_SCHEMA = 'edara.experiment-measurement-plan/v1'
PLAN_REVIEW_SCHEMA = 'edara.experiment-measurement-review/v1'
PARTITIONED_REVIEW_SCHEMA = 'edara.experiment-measurement-review/v2'
GROUPED_IMPLEMENTATION_SCHEMA = 'edara.experiment-implementation/v3'
GROUPED_RESULT_SCHEMA = 'edara.experiment-result/v3'
COLLECTION_RESULT_SCHEMA = 'edara.experiment-result/v4'
GROUPED_OUTPUT_SCHEMA = 'edara.grouped-measurements/v1'
CHECKER_SCHEMA = 'edara.experiment-checker/v1'
DIAGNOSTIC_CHECKER_SCHEMA = 'edara.experiment-checker/v2'
REVISED_REVIEW_SCHEMA = 'edara.experiment-measurement-review/v3'
CASE_REVIEW_SCHEMA = 'edara.experiment-measurement-review/v4'
EARLY_IMPLEMENTATION_SCHEMA = 'edara.experiment-implementation/v4'
VERIFICATION_SCHEMA = 'edara.experiment-verification/v1'


def _fields(value, fields, label):
    if not isinstance(value, Mapping):
        raise ArtifactValidationError(f'{label} must be an object.')
    expected=set(fields.split())
    if set(value) != expected:
        raise ArtifactValidationError(f'{label} fields differ: missing={sorted(expected-set(value))!r}; '
            f'unexpected={sorted(set(value)-expected)!r}.')
    return value


def _positive(value, label):
    if type(value) is not int or value <= 0:
        raise ArtifactValidationError(f'{label} must be a positive integer.')
    return value


def _dimensions(value):
    if not isinstance(value, Mapping) or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or not v
            for k, v in value.items()):
        raise ArtifactValidationError('Dimensions require declared string names and values.')
    return dict(value)


def result_key(row):
    """Canonical identity includes dimensions; metric names alone are not unique."""
    return (row['metric'], row['component'], tuple(sorted(_dimensions(row['dimensions']).items())))


def specification_key(row):
    return row['metric'] + '::' + row['component']


def expanded_groups(groups, field='dimensions'):
    """Expand explicit axis values; counts describe each cell, never grid size."""
    for group in groups:
        _fields(group, field+' expected_count', 'Measurement group')
        _positive(group['expected_count'], 'Per-group sample count')
        axes = group[field]
        if not isinstance(axes, Mapping):
            raise ArtifactValidationError('Group axes must name explicit values.')
        names, values = [], []
        for name, domain in axes.items():
            _text(name, 'Dimension name')
            domain = domain if isinstance(domain, list) else [domain]
            if (not domain or any(not isinstance(v, str) or not v for v in domain)
                    or len(set(domain)) != len(domain)):
                raise ArtifactValidationError('An axis needs distinct nonempty string values.')
            names.append(name); values.append(domain)
        for combination in product(*values):
            yield {field:dict(zip(names,combination)), 'expected_count':group['expected_count']}


def validate_plan_payload(value):
    _fields(value, 'raw_tables metrics decision_rules', 'Measurement plan payload')
    if not isinstance(value['raw_tables'], list) or not value['raw_tables']:
        raise ArtifactValidationError('Measurement plan requires original raw tables.')
    from .container_execution import relative_file
    paths = set()
    for table in value['raw_tables']:
        _fields(table, 'path columns sample_key groups pairing', 'Raw table')
        path = relative_file(table['path'])
        if path in paths or not path.endswith('.csv'):
            raise ArtifactValidationError('Raw CSV paths must be unique.')
        paths.add(path)
        if not isinstance(table['columns'], list) or not table['columns']:
            raise ArtifactValidationError('Raw columns are required.')
        names = []
        for column in table['columns']:
            _fields(column, 'name meaning unit kind', 'Raw column')
            for key in ('name', 'meaning', 'unit'):
                _text(column[key], 'Raw column ' + key)
            if column['kind'] not in {'measurement', 'parameter', 'reference'}:
                raise ArtifactValidationError('Raw column origin must be declared.')
            names.append(column['name'])
        if len(set(names)) != len(names):
            raise ArtifactValidationError('Raw column names repeat.')
        keys = _string_list(table['sample_key'], 'Sample key', nonempty=True)
        if not set(keys) <= set(names):
            raise ArtifactValidationError('Sample key names unknown columns.')
        if not isinstance(table['groups'], list) or not table['groups']:
            raise ArtifactValidationError('Raw tables require expected sample coverage.')
        raw_identities = set()
        for group in expanded_groups(table['groups'], 'where'):
            _fields(group, 'where expected_count', 'Raw group')
            if not set(_dimensions(group['where'])) <= set(names):
                raise ArtifactValidationError('Raw group filter names unknown columns.')
            _positive(group['expected_count'], 'Raw expected count')
            identity = tuple(sorted(group['where'].items()))
            if identity in raw_identities:
                raise ArtifactValidationError('Expected raw group repeats after axis expansion.')
            raw_identities.add(identity)
        if not isinstance(table['pairing'], list):
            raise ArtifactValidationError('Pairing rules must be explicit.')
        for pair in table['pairing']:
            _fields(pair, 'group_columns sample_columns condition_column conditions', 'Pairing rule')
            columns = [*_string_list(pair['group_columns'], 'Pairing groups'),
                       *_string_list(pair['sample_columns'], 'Pairing samples', nonempty=True),
                       _text(pair['condition_column'], 'Pairing condition')]
            if not set(columns) <= set(names):
                raise ArtifactValidationError(f'Pairing in {path} uses unknown columns: {sorted(set(columns)-set(names))!r}.')
            _string_list(pair['conditions'], 'Paired conditions', nonempty=True)
    if not isinstance(value['metrics'], list) or not value['metrics']:
        raise ArtifactValidationError('Measurement plan requires metrics.')
    specifications = {}
    identities = set()
    for spec in value['metrics']:
        _fields(spec, 'metric component unit purpose definition groups depends_on absolute_tolerance relative_tolerance undefined_reason', 'Metric specification')
        for key in ('metric', 'component', 'unit', 'definition'):
            _text(spec[key], 'Metric ' + key)
        if '::' in spec['metric'] or '::' in spec['component']:
            raise ArtifactValidationError('Metric/component may not contain the identity separator.')
        identity = specification_key(spec)
        if identity in specifications:
            raise ArtifactValidationError('Metric/component specification repeats.')
        specifications[identity] = spec
        if spec['purpose'] not in {'decision', 'execution_validity', 'descriptive'}:
            raise ArtifactValidationError('Metric purpose is unknown.')
        for key in ('absolute_tolerance', 'relative_tolerance'):
            if type(spec[key]) not in {int, float} or not math.isfinite(spec[key]) or spec[key] < 0:
                raise ArtifactValidationError('Metric tolerances must be finite and nonnegative.')
        _text(spec['undefined_reason'], 'Declared undefined condition', optional=True)
        _string_list(spec['depends_on'], 'Metric dependencies')
        if not isinstance(spec['groups'], list) or not spec['groups']:
            raise ArtifactValidationError('Each metric requires its expected result groups.')
        for group in expanded_groups(spec['groups']):
            _fields(group, 'dimensions expected_count', 'Metric group')
            _positive(group['expected_count'], 'Metric expected count')
            key = result_key(dict(spec, **group))
            if key in identities:
                raise ArtifactValidationError('Expected grouped result repeats.')
            identities.add(key)
    errors=[]
    for key,spec in specifications.items():
        unknown=sorted(set(spec['depends_on'])-set(specifications))
        if unknown:
            errors.append(f'{key}.depends_on has undeclared calculations: {unknown!r}')
    rules = value['decision_rules']
    if not isinstance(rules, list) or not rules:
        raise ArtifactValidationError('Measurement plan requires the scientific decision rules.')
    ids = set()
    roots = set()
    for rule in rules:
        _fields(rule, 'rule_id kind statement required_metrics', 'Decision rule')
        _text(rule['rule_id'], 'Rule identity')
        _text(rule['statement'], 'Decision statement')
        if rule['rule_id'] in ids or rule['kind'] not in {'claim', 'execution_validity', 'inconclusive'}:
            raise ArtifactValidationError('Decision rule identity or kind is invalid.')
        ids.add(rule['rule_id'])
        refs = _string_list(rule['required_metrics'], f"decision_rules[{rule['rule_id']}].required_metrics")
        if not refs and rule['kind'] != 'execution_validity':
            errors.append(f"decision_rules[{rule['rule_id']}].required_metrics needs at least one calculation")
        if not set(refs) <= set(specifications):
            errors.append(f"decision_rules[{rule['rule_id']}].required_metrics has undeclared calculations: {sorted(set(refs)-set(specifications))!r}")
        descriptive=[k for k in refs if k in specifications and specifications[k]['purpose']=='descriptive']
        if descriptive:
            errors.append(f"decision_rules[{rule['rule_id']}]: decision calculations cannot be downgraded to descriptive: {descriptive!r}")
        roots.update(refs)
    unused=[k for k,s in specifications.items() if s['purpose']!='descriptive' and k not in roots]
    if unused:
        errors.append(f'Key calculations need a decision or validity rule: {unused!r}')
    if errors:
        raise ArtifactValidationError('Measurement references require correction:\n'+'\n'.join(errors))
    return dict(value)


def critical_specifications(payload):
    specs = {specification_key(s): s for s in payload['metrics']}
    critical = {k for k, s in specs.items() if s['purpose'] != 'descriptive'}
    pending = list(critical)
    while pending:
        for dep in specs[pending.pop()]['depends_on']:
            if dep not in critical:
                critical.add(dep)
                pending.append(dep)
    return critical


def validate_measurement_plan(value):
    _fields(value, 'schema_version plan_id source_state_ref execution_card_sha256 experiment_plan_sha256 method_sha256 design_origin_sha256 resource_summary_sha256 proposer_receipt_sha256 payload created_at', 'Measurement plan')
    if value['schema_version'] not in {PLAN_SCHEMA, LEGACY_PLAN_SCHEMA}:
        raise ArtifactValidationError('Unsupported measurement plan version.')
    StateRef.parse(value['source_state_ref'])
    for name in ('execution_card_sha256', 'experiment_plan_sha256', 'method_sha256',
                 'design_origin_sha256', 'resource_summary_sha256', 'proposer_receipt_sha256'):
        _sha(value[name], name)
    if value['schema_version'] == LEGACY_PLAN_SCHEMA:
        for table in value['payload']['raw_tables']:
            for group in table['groups']:_dimensions(group['where'])
        for spec in value['payload']['metrics']:
            for group in spec['groups']:_dimensions(group['dimensions'])
    validate_plan_payload(value['payload'])
    _utc(value['created_at'], 'Measurement creation time')
    body = {k: v for k, v in value.items() if k != 'plan_id'}
    if value['plan_id'] != _content_id('measurement-plan', body):
        raise ArtifactValidationError('Measurement plan identity differs from its contents.')
    return dict(value)


def validate_plan_card(plan, card):
    """Every declared card metric survives; importance is decided by the review."""
    from .skill_contracts import canonical_sha256
    validate_measurement_plan(plan)
    if (plan['execution_card_sha256'] != canonical_sha256(card)
            or any(plan[k] != card[k] for k in ('method_sha256', 'experiment_plan_sha256'))):
        raise ArtifactValidationError('Measurement plan belongs to another design.')
    required={m['metric'] for m in card['measurements']}
    actual={m['metric'] for m in plan['payload']['metrics']}
    if not required <= actual:
        raise ArtifactValidationError(f'Measurement plan omits execution-card metrics: {sorted(required-actual)!r}.')


def validate_measurement_review(value):
    cases = value.get('schema_version') == CASE_REVIEW_SCHEMA
    revised = value.get('schema_version') in {REVISED_REVIEW_SCHEMA,CASE_REVIEW_SCHEMA}
    extra = ' part_receipt_sha256s' if value.get('schema_version') in {PARTITIONED_REVIEW_SCHEMA, REVISED_REVIEW_SCHEMA,CASE_REVIEW_SCHEMA} else ''
    if revised:
        extra += ' previous_review_sha256 failure_checker_sha256 resource_preparation_sha256 part_sources dispositions'
    if cases:
        extra += ' definition_review_sha256 qualification_issue_sha256'
    _fields(value, 'schema_version review_id source_state_ref measurement_plan_sha256 execution_card_sha256 design_origin_sha256 reviewer_identity reviewer_receipt_sha256 verdict issues validation_cases created_at'+extra, 'Measurement review')
    if value['schema_version'] not in {PLAN_REVIEW_SCHEMA, PARTITIONED_REVIEW_SCHEMA, REVISED_REVIEW_SCHEMA,CASE_REVIEW_SCHEMA}:
        raise ArtifactValidationError('Unsupported measurement review version.')
    if cases:
        _sha(value['definition_review_sha256'],'Case definition qualification')
        if value['qualification_issue_sha256'] is not None:
            _sha(value['qualification_issue_sha256'],'Case qualification issue')
    if extra:
        parts = value['part_receipt_sha256s']
        if not isinstance(parts, list) or not parts or len(set(parts)) != len(parts) or parts[-1] != value['reviewer_receipt_sha256']:
            raise ArtifactValidationError('Partitioned review needs its ordered distinct original receipts.')
        for part in parts:
            _sha(part, 'Review part receipt')
    if revised:
        _sha(value['resource_preparation_sha256'],'Case review resources')
        for key in ('previous_review_sha256','failure_checker_sha256'):
            if value[key] is not None:
                _sha(value[key],key)
        if (value['previous_review_sha256'] is None) != (value['failure_checker_sha256'] is None):
            raise ArtifactValidationError('Case revision requires both original review and failed checker.')
        sources = value['part_sources']
        if not isinstance(sources,list) or not sources or len({r['part'] for r in sources}) != len(sources):
            raise ArtifactValidationError('Case review requires distinct part sources.')
        fresh = []
        for source in sources:
            _fields(source,'part source_review_sha256 receipt_sha256','Review part source')
            _text(source['part'],'Calculation part')
            _sha(source['receipt_sha256'],'Calculation receipt')
            if source['source_review_sha256'] is None:
                fresh.append(source['receipt_sha256'])
            elif source['source_review_sha256'] != value['previous_review_sha256']:
                raise ArtifactValidationError('Retained calculation has an unrelated review source.')
        if fresh != value['part_receipt_sha256s'] or not isinstance(value['dispositions'],list):
            raise ArtifactValidationError('Case review fresh receipts or dispositions differ.')
    StateRef.parse(value['source_state_ref'])
    for name in ('measurement_plan_sha256', 'execution_card_sha256', 'design_origin_sha256', 'reviewer_receipt_sha256'):
        _sha(value[name], name)
    _fields(value['reviewer_identity'], 'adapter_id model_id provider_endpoint_id', 'Measurement reviewer')
    for item in value['reviewer_identity'].values():
        _text(item, 'Reviewer identity')
    _string_list(value['issues'], 'Measurement review issues')
    if value['verdict'] not in {'accepted', 'revision_required', 'design_revision_required'} or (value['verdict'] == 'accepted') != (not value['issues']):
        raise ArtifactValidationError('Measurement review verdict differs from its issues.')
    validate_validation_cases(value['validation_cases'], required=value['verdict'] == 'accepted')
    _utc(value['created_at'], 'Measurement review time')
    body = {k: v for k, v in value.items() if k != 'review_id'}
    if value['review_id'] != _content_id('measurement-review', body):
        raise ArtifactValidationError('Measurement review identity differs.')
    return dict(value)


def validate_validation_cases(cases, *, required=True):
    if not isinstance(cases, list) or (required and not cases):
        raise ArtifactValidationError('Accepted measurement review needs known-answer calculation cases.')
    from .container_execution import relative_file
    ids = set()
    for case in cases:
        _fields(case, 'case_id explanation raw_files expected_measurements', 'Known-answer case')
        _text(case['case_id'], 'Known-answer case identity')
        _text(case['explanation'], 'Known-answer derivation')
        if case['case_id'] in ids:
            raise ArtifactValidationError('Known-answer case identity repeats.')
        ids.add(case['case_id'])
        if not isinstance(case['raw_files'], list) or not case['raw_files']:
            raise ArtifactValidationError('Known-answer case requires raw inputs.')
        paths = set()
        for row in case['raw_files']:
            _fields(row, 'path content', 'Known-answer file')
            path = relative_file(row['path'])
            if path in paths or not isinstance(row['content'], str):
                raise ArtifactValidationError('Known-answer file content or path is invalid.')
            paths.add(path)
        rows = parse_grouped_output(canonical_json_bytes(dict(schema_version=GROUPED_OUTPUT_SCHEMA,
            measurements=case['expected_measurements'])))
        if not rows:
            raise ArtifactValidationError('Known-answer case requires independently specified answers.')
    return cases


def validate_review_coverage(review, plan):
    """Known answers must cover critical definitions and use declared raw inputs."""
    validate_measurement_review(review)
    specs = {specification_key(s): s for s in plan['payload']['metrics']}
    expected = {result_key(dict(spec, **group)) for spec in specs.values()
                for group in expanded_groups(spec['groups'])}
    covered = set()
    raw_paths = {t['path'] for t in plan['payload']['raw_tables']}
    for case in review['validation_cases']:
        if not {r['path'] for r in case['raw_files']} <= raw_paths:
            raise ArtifactValidationError('Known-answer case uses an undeclared raw file.')
        for row in case['expected_measurements']:
            key = specification_key(row)
            if key not in specs or row['unit'] != specs[key]['unit']:
                raise ArtifactValidationError('Known-answer metric or unit differs from the plan.')
            if plan['schema_version'] == PLAN_SCHEMA and result_key(row) not in expected:
                raise ArtifactValidationError('Known-answer dimensions are absent from the frozen result groups. '
                    'If the plan omits required axes, return revision_required instead of accepting it.')
            covered.add(key)
    if review['verdict']=='accepted' and not critical_specifications(plan['payload']) <= covered:
        raise ArtifactValidationError('Known-answer cases omit a critical calculation or its dependency.')
    return review


def check_raw_tables(payload, raw):
    """Check declared sample identity/coverage without trusting candidate aggregates."""
    errors = []
    for table in payload['raw_tables']:
        path = table['path']
        try:
            reader = csv.DictReader(io.StringIO(raw[path].decode('utf-8-sig')))
            names = [c['name'] for c in table['columns']]
            if reader.fieldnames != names:
                raise ValueError('raw columns differ from their reviewed order and names')
            identities=set();duplicate=False;outside=False
            expanded=list(expanded_groups(table['groups'], 'where'))
            counts=[0]*len(expanded);selectors={}
            pairs=[{} for _ in table['pairing']]
            for i,group in enumerate(expanded):
                keys=tuple(sorted(group['where']))
                selectors.setdefault(keys,{}).setdefault(tuple(group['where'][k] for k in keys),[]).append(i)
            for row in reader:
                if None in row or any(v is None for v in row.values()):
                    raise ValueError('malformed raw rows')
                identity=tuple(row[k] for k in table['sample_key'])
                duplicate |= identity in identities
                identities.add(identity)
                matched=False
                for keys,index in selectors.items():
                    for i in index.get(tuple(row[k] for k in keys),[]):
                        counts[i]+=1;matched=True
                outside |= not matched
                for pair,groups in zip(table['pairing'],pairs):
                    condition=row[pair['condition_column']]
                    if condition in pair['conditions']:
                        key=tuple(row[k] for k in pair['group_columns'])
                        sample=tuple(row[k] for k in pair['sample_columns'])
                        groups.setdefault(key,{}).setdefault(condition,Counter())[sample]+=1
            if duplicate:
                errors.append(f'{path}: duplicate sample identity')
            for group,count in zip(expanded,counts):
                if count != group['expected_count']:
                    errors.append(f"{path}: sample count differs for {group['where']!r}: {count} != {group['expected_count']}")
            if outside:
                errors.append(f'{path}: rows outside declared sample groups')
            for pair,groups in zip(table['pairing'],pairs):
                if not groups:
                    errors.append(f'{path}: no declared paired samples')
                for key, group in groups.items():
                    samples = [group.get(c, Counter()) for c in pair['conditions']]
                    if any(s != samples[0] for s in samples[1:]) or any(n != 1 for s in samples for n in s.values()):
                        errors.append(f'{path}: missing/duplicate paired samples in {key!r}')
        except (KeyError, ValueError, UnicodeError, csv.Error) as error:
            errors.append(f'{path}: {error}')
    return errors


def parse_grouped_output(raw):
    payload = json.loads(raw)
    _fields(payload, 'schema_version measurements', 'Grouped output')
    if payload['schema_version'] != GROUPED_OUTPUT_SCHEMA or not isinstance(payload['measurements'], list):
        raise ArtifactValidationError('Unsupported grouped output.')
    identities = set()
    for row in payload['measurements']:
        _fields(row, 'metric component dimensions value unit sample_count undefined_reason', 'Grouped measurement')
        for key in ('metric', 'component', 'unit'):
            _text(row[key], 'Measurement ' + key)
        _positive(row['sample_count'], 'Measurement sample count')
        _text(row['undefined_reason'], 'Undefined result reason', optional=True)
        if row['value'] is None:
            if row['undefined_reason'] is None:
                raise ArtifactValidationError('Undefined measurement requires a declared reason.')
        elif (type(row['value']) not in {int, float} or not math.isfinite(row['value'])
              or row['undefined_reason'] is not None):
            raise ArtifactValidationError('Measurement must be finite or explicitly undefined.')
        key = result_key(row)
        if key in identities:
            raise ArtifactValidationError('Duplicate grouped measurement identity.')
        identities.add(key)
    return payload['measurements']


def compare_grouped_results(payload, reported, recomputed, *, raw_errors=()):
    """The Harness compares data, never accepts a checker-provided passed flag."""
    validate_plan_payload(payload)
    critical = critical_specifications(payload)
    expected = {}
    for spec in payload['metrics']:
        for group in expanded_groups(spec['groups']):
            expected[result_key(dict(spec, **group))] = (spec, group)
    actual = {result_key(r): r for r in reported}
    checked = {result_key(r): r for r in recomputed}
    errors = list(raw_errors)
    if len(actual) != len(reported) or len(checked) != len(recomputed):
        errors.append('duplicate grouped result')
    if set(actual) - set(expected) or set(checked) - set(expected):
        errors.append('unexpected result groups')
    checks = []
    for key, (spec, group) in expected.items():
        row, independent = actual.get(key), checked.get(key)
        required = specification_key(spec) in critical
        reason, status = 'Descriptive result retained without independent recomputation.', 'not_checked'
        candidates = [r for r in (row, independent) if r is not None]
        if row is None or any(r['unit'] != spec['unit'] or r['sample_count'] != group['expected_count'] for r in candidates):
            status, reason = 'invalid', 'Required group, unit or sample count differs.'
        elif any((r['value'] is None and (spec['undefined_reason'] is None or r['undefined_reason'] != spec['undefined_reason']))
                 or (r['value'] is not None and (type(r['value']) not in {int, float} or not math.isfinite(r['value']))) for r in candidates):
            status, reason = 'invalid', 'Value or undefined condition differs from the reviewed plan.'
        elif independent is None and required:
            status, reason = 'invalid', 'Key calculation lacks its independent result.'
        elif independent is not None:
            if row['value'] is None or independent['value'] is None:
                equal = row['value'] is independent['value'] and row['undefined_reason'] == independent['undefined_reason']
            else:
                equal = math.isclose(row['value'], independent['value'], rel_tol=spec['relative_tolerance'], abs_tol=spec['absolute_tolerance'])
            status, reason = ('verified', 'Independent calculation agrees.') if equal else ('mismatch', 'Aggregate differs from independent calculation.')
        checks.append(dict(metric=key[0], component=key[1], dimensions=dict(key[2]),
                           required=required, status=status, reason=reason,
                           reported_value=None if row is None else row['value'],
                           recomputed_value=None if independent is None else independent['value']))
    valid = not errors and all(c['status'] != 'invalid' and (not c['required'] or c['status'] == 'verified') for c in checks)
    return dict(valid=valid, checks=checks, errors=errors)


def derive_unverified_result(*, implementation, attempt, source_state_ref, raw, artifacts):
    """Persist formal outputs before any external checker or interpretation call."""
    from .skill_contracts import canonical_sha256
    missing = sorted({r['path'] for r in implementation['output_bindings']} - set(raw))
    try:
        rows = parse_grouped_output(raw[implementation['metrics_path']])
    except (KeyError, ValueError, UnicodeError, ArtifactValidationError) as error:
        rows = []
        missing.append('valid_grouped_metrics: '+str(error))
    body = dict(schema_version=GROUPED_RESULT_SCHEMA, source_state_ref=source_state_ref,
        attempt_sha256=canonical_sha256(attempt), execution_card_sha256=attempt['execution_card_sha256'],
        measurement_plan_sha256=implementation['measurement_plan_sha256'], verification_sha256=None,
        prior_result_sha256=None, status='incomplete' if attempt['status']=='succeeded' else 'failed',
        measurements=[dict(row, source_file=implementation['metrics_path']) for row in rows],
        missing_artifacts=missing, raw_artifacts=artifacts, metric_checks=[],
        execution_validity='unverified' if attempt['status']=='succeeded' and not missing else 'invalid',
        created_at=attempt['finished_at'])
    if implementation['schema_version']=='edara.experiment-implementation/v5':
        body.update(schema_version=COLLECTION_RESULT_SCHEMA,
            collection_status='complete' if attempt['status']=='succeeded' and not missing else 'incomplete' if attempt['status']=='succeeded' else 'failed',
            verification_status='pending')
    return validate_grouped_result(dict(body, result_id=_content_id('experiment-result', body)))


def derive_verified_result(original, verification, *, source_state_ref):
    from .skill_contracts import canonical_sha256
    validate_grouped_result(original)
    if verification['original_result_sha256'] != canonical_sha256(original):
        raise ArtifactValidationError('Verification belongs to another original result.')
    valid = (original['execution_validity'] != 'invalid' and not original['missing_artifacts']
             and verification['comparison']['valid'])
    body = {k: v for k, v in original.items() if k != 'result_id'}
    body.update(source_state_ref=source_state_ref, verification_sha256=canonical_sha256(verification),
        prior_result_sha256=canonical_sha256(original), created_at=verification['created_at'],
        status='complete' if valid else original['status'], execution_validity='valid' if valid else 'invalid',
        metric_checks=verification['comparison']['checks'])
    if original['schema_version']==COLLECTION_RESULT_SCHEMA:
        process=verification['operation']['result']
        if process is None or process['exit_code']!=0 or process['oom_killed'] or verification.get('output_diagnostics'):
            status='checker_failed'
        elif verification.get('input_diagnostics'):
            status='input_invalid'
        elif verification['comparison']['valid']:
            status='consistent'
        else:
            status='mismatch'
        body.update(verification_status=status,
            execution_validity='invalid' if original['collection_status']!='complete' or status=='input_invalid' else 'valid' if valid else 'unverified')
    return validate_grouped_result(dict(body, result_id=_content_id('experiment-result', body)))


def validate_grouped_result(value):
    separated=value.get('schema_version')==COLLECTION_RESULT_SCHEMA
    _fields(value, 'schema_version result_id source_state_ref attempt_sha256 execution_card_sha256 measurement_plan_sha256 verification_sha256 prior_result_sha256 status measurements missing_artifacts raw_artifacts metric_checks execution_validity created_at'+(' collection_status verification_status' if separated else ''), 'Grouped experiment result')
    if value['schema_version'] not in {GROUPED_RESULT_SCHEMA,COLLECTION_RESULT_SCHEMA}:
        raise ArtifactValidationError('Unsupported grouped result.')
    StateRef.parse(value['source_state_ref'])
    for key in ('attempt_sha256', 'execution_card_sha256', 'measurement_plan_sha256'):
        _sha(value[key], key)
    for key in ('verification_sha256', 'prior_result_sha256'):
        if value[key] is not None:
            _sha(value[key], key)
    _utc(value['created_at'], 'Grouped result time')
    rows = value['measurements']
    if not isinstance(rows, list) or any(not isinstance(r, Mapping) or 'source_file' not in r for r in rows):
        raise ArtifactValidationError('Grouped measurements require their original output file.')
    parse_grouped_output(canonical_json_bytes(dict(schema_version=GROUPED_OUTPUT_SCHEMA,
        measurements=[{k: v for k, v in r.items() if k != 'source_file'} for r in rows])))
    _string_list(value['missing_artifacts'], 'Missing grouped outputs')
    from .store_v2 import ObjectRef
    from .container_execution import relative_file
    if not isinstance(value['raw_artifacts'], list) or not isinstance(value['metric_checks'], list):
        raise ArtifactValidationError('Grouped result requires original bytes and explicit verification state.')
    paths = set()
    for row in value['raw_artifacts']:
        _fields(row, 'path object_ref step_ids', 'Grouped raw artifact')
        path = relative_file(row['path'])
        ref = ObjectRef.parse(row['object_ref'])
        if (path in paths or ref.kind != 'experiment_file' or ref.object_schema != 'edara.experiment-file/v1'
                or ref.run_id != value['source_state_ref']['run_id']):
            raise ArtifactValidationError('Grouped output identity or run differs.')
        paths.add(path)
        _string_list(row['step_ids'], 'Raw output steps')
    if any(r['source_file'] not in paths for r in rows):
        raise ArtifactValidationError('Grouped measurements lack their saved source bytes.')
    if value['execution_validity'] not in {'unverified', 'valid', 'invalid'} or value['status'] not in {'complete', 'incomplete', 'failed'}:
        raise ArtifactValidationError('Grouped result status is invalid.')
    if value['verification_sha256'] is None:
        if value['execution_validity'] == 'valid' or value['metric_checks'] or value['prior_result_sha256'] is not None:
            raise ArtifactValidationError('Unverified result cannot claim independent checking.')
    elif value['prior_result_sha256'] is None:
        raise ArtifactValidationError('Verification must preserve the original unverified result.')
    if value['status'] == 'complete' and (value['execution_validity'] != 'valid' or value['missing_artifacts'] or not value['metric_checks']):
        raise ArtifactValidationError('Complete grouped results require complete verified measurements.')
    if separated:
        if (value['collection_status'] not in {'complete','incomplete','failed'}
                or value['verification_status'] not in {'pending','consistent','mismatch','checker_failed','input_invalid'}
                or (value['verification_sha256'] is None)!=(value['verification_status']=='pending')
                or (value['collection_status']=='complete' and bool(value['missing_artifacts']))
                or (value['execution_validity']=='valid' and (value['collection_status']!='complete' or value['verification_status']!='consistent'))):
            raise ArtifactValidationError('Collection and verification qualifications contradict their records.')
    body = {k: v for k, v in value.items() if k != 'result_id'}
    if value['result_id'] != _content_id('experiment-result', body):
        raise ArtifactValidationError('Grouped result identity differs.')
    return dict(value)


CODECS = (
    ObjectCodec('research_artifact', LEGACY_PLAN_SCHEMA, validate_measurement_plan, 'artifact_json'),
    ObjectCodec('research_artifact', PLAN_SCHEMA, validate_measurement_plan, 'artifact_json'),
    ObjectCodec('research_artifact', PLAN_REVIEW_SCHEMA, validate_measurement_review, 'artifact_json'),
    ObjectCodec('research_artifact', PARTITIONED_REVIEW_SCHEMA, validate_measurement_review, 'artifact_json'),
    ObjectCodec('research_artifact', REVISED_REVIEW_SCHEMA, validate_measurement_review, 'artifact_json'),
    ObjectCodec('research_artifact', CASE_REVIEW_SCHEMA, validate_measurement_review, 'artifact_json'),
)
