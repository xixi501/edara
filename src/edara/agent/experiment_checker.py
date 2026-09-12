"""Frozen independent checker code and Harness-owned isolated recomputation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from edara.errors import ArtifactValidationError
from .container_execution import file_manifest, relative_file
from .contracts import canonical_json_bytes
from .experiment_cycle import _content_id, _d_directory, _sha, _text, _utc
from .grouped_measurements import (
    CHECKER_SCHEMA, DIAGNOSTIC_CHECKER_SCHEMA, VERIFICATION_SCHEMA, GROUPED_OUTPUT_SCHEMA, _fields,
    check_raw_tables, compare_grouped_results, critical_specifications,
    parse_grouped_output, result_key, specification_key, validate_measurement_plan, expanded_groups,
)
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, _checked_path


def validate_checker_payload(payload):
    _fields(payload, 'files entrypoint summary', 'Checker code output')
    _text(payload['summary'], 'Checker implementation summary')
    if not isinstance(payload['files'], list) or not payload['files']:
        raise ArtifactValidationError('Checker needs actual Python source.')
    paths = set()
    for item in payload['files']:
        _fields(item, 'path content', 'Checker source')
        path = relative_file(item['path'])
        if path.casefold() in paths or not path.endswith('.py') or not isinstance(item['content'], str):
            raise ArtifactValidationError('Checker requires distinct Python source files.')
        paths.add(path.casefold())
        try:
            compile(item['content'], path, 'exec')
        except SyntaxError as error:
            raise ArtifactValidationError(f'Checker syntax error in {path}: {error}') from error
    if relative_file(payload['entrypoint']).casefold() not in paths:
        raise ArtifactValidationError('Checker entrypoint lacks its actual source.')
    return dict(payload)


def validate_checker(value):
    _fields(value, 'schema_version checker_id source_state_ref measurement_plan_sha256 measurement_review_sha256 proposer_receipt_sha256 entrypoint summary source_artifacts files validation_runs created_at', 'Independent checker')
    if value['schema_version'] not in {CHECKER_SCHEMA, DIAGNOSTIC_CHECKER_SCHEMA}:
        raise ArtifactValidationError('Unsupported checker version.')
    StateRef.parse(value['source_state_ref'])
    for key in ('measurement_plan_sha256', 'measurement_review_sha256', 'proposer_receipt_sha256'):
        _sha(value[key], key)
    relative_file(value['entrypoint'])
    _text(value['summary'], 'Checker summary')
    _utc(value['created_at'], 'Checker time')
    if not isinstance(value['files'], list) or not value['files'] or not isinstance(value['source_artifacts'], list):
        raise ArtifactValidationError('Checker source bytes must be preserved.')
    manifests = {r['path']: (r['sha256'], r['size_bytes']) for r in value['files']}
    if len(manifests) != len(value['files']) or len(value['source_artifacts']) != len(manifests):
        raise ArtifactValidationError('Checker source manifest repeats or omits files.')
    for row in value['source_artifacts']:
        _fields(row, 'path object_ref', 'Checker stored source')
        ref = ObjectRef.parse(row['object_ref'])
        if (ref.kind != 'experiment_file' or ref.run_id != value['source_state_ref']['run_id']
                or manifests.get(relative_file(row['path'])) != (ref.sha256, ref.size_bytes)):
            raise ArtifactValidationError('Checker original source differs from its manifest.')
    if value['entrypoint'] not in manifests or not isinstance(value['validation_runs'], list) or not value['validation_runs']:
        raise ArtifactValidationError('Checker lacks its entrypoint or known-answer execution.')
    for run in value['validation_runs']:
        _fields(run, 'case_id operation records comparison', 'Checker validation run')
        from .isolated_experiment import validate_collected_operation
        record = validate_collected_operation(run['operation'])
        if record['binding']['kind'] != 'verification' or record['binding']['source_files'] != value['files']:
            raise ArtifactValidationError('Checker validation uses a different source or execution kind.')
        if not isinstance(run['records'], list) or not isinstance(run['comparison'], dict):
            raise ArtifactValidationError('Checker validation must preserve its observed outputs.')
    body = {k: v for k, v in value.items() if k != 'checker_id'}
    if value['checker_id'] != _content_id('experiment-checker', body):
        raise ArtifactValidationError('Checker content identity differs.')
    return dict(value)


def checked_write(path, raw):
    path = _checked_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() != raw:
        raise StateStoreError('Frozen verification input or source changed.')
    if not path.exists():
        path.write_bytes(raw)


def checker_sources(checker, workspace):
    return [dict(path=row['path'], sha256=row['object_ref']['sha256'],
                 content=workspace.read_bytes(row['object_ref']['sha256'], suffix='experiment').decode('utf-8'))
            for row in checker['source_artifacts']]


def calculation_queries(plan, *, answers=None):
    if answers is not None:
        return [{k: v for k, v in row.items() if k not in {'value', 'undefined_reason'}} for row in answers]
    critical = critical_specifications(plan['payload'])
    return [dict(metric=spec['metric'], component=spec['component'], unit=spec['unit'],
                 dimensions=group['dimensions'], sample_count=group['expected_count'])
            for spec in plan['payload']['metrics'] if specification_key(spec) in critical for group in expanded_groups(spec['groups'])]


def verification_input(plan, raw, queries, *, calculation_test=False):
    declared = {table['path'] for table in plan['payload']['raw_tables']}
    # Explicit allowlist: candidate code and aggregate answers are not inputs.
    if set(raw) - declared:
        raise StateStoreError('Checker input contains an undeclared raw file.')
    if 'verification-input.json' in declared:
        raise StateStoreError('Raw filename conflicts with the fixed verification manifest.')
    return dict(schema_version='edara.checker-input/v1', measurement_plan=plan,
                mode='calculation_test' if calculation_test else 'formal',
                queries=queries, raw_files=[dict(path=p, sha256=hashlib.sha256(b).hexdigest()) for p, b in sorted(raw.items())])


def execute_checker(executor, workspace, *, root, sources, entrypoint, plan, raw, queries,
                    operation_id, calculation_test=False):
    """Both known-answer cases and formal checks use the same fixed entrypoint."""
    root = _d_directory(Path(root), create=True)
    source_dir, input_dir = root/'source', root/'inputs'
    source_dir.mkdir(exist_ok=True)
    input_dir.mkdir(exist_ok=True)
    for item in sources:
        checked_write(source_dir/relative_file(item['path']), item['content'].encode('utf-8'))
    manifest = verification_input(plan, raw, queries, calculation_test=calculation_test)
    for path, data in raw.items():
        checked_write(input_dir/relative_file(path), data)
    checked_write(input_dir/'verification-input.json', canonical_json_bytes(manifest))
    if {r['path'] for r in file_manifest(input_dir)} != set(raw) | {'verification-input.json'}:
        raise StateStoreError('Verification directory contains undeclared material.')
    operation_dir = root/'operation'
    record = executor.execute(operation_directory=operation_dir, operation_id=operation_id,
        source_directory=source_dir, source_files=file_manifest(source_dir), input_directory=input_dir,
        entrypoint=entrypoint, arguments=['--input', '/inputs/verification-input.json', '--output', '/outputs/recomputed.json'],
        kind='verification', card_sha256=plan['execution_card_sha256'])
    from .isolated_experiment import validate_collected_operation
    validate_collected_operation(record)
    records, output = [], {}
    for name in ('stdout.log', 'stderr.log'):
        data = (operation_dir/name).read_bytes()
        records.append(dict(path=name, object_ref=workspace.write_bytes(data, suffix='experiment')))
    for row in record['result']['output_files']:
        data = _checked_path(operation_dir/'outputs'/relative_file(row['path'])).read_bytes()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            raise StateStoreError('Collected verification output changed.')
        records.append(dict(path='outputs/'+row['path'], object_ref=workspace.write_bytes(data, suffix='experiment')))
        output[row['path']] = data
    rows, errors = checker_output(record, output)
    return record, records, rows, errors


def checker_output(record, output):
    """Interpret collected bytes identically during execution and commit/audit."""
    process = record['result']
    errors = []
    rows = []
    if record.get('stop_reason') or process['exit_code'] or process['oom_killed'] or not process['source_unchanged']:
        errors.append('verification_process_failed')
    try:
        rows = parse_grouped_output(output['recomputed.json'])
    except (KeyError, ValueError, UnicodeError, ArtifactValidationError) as error:
        errors.append('verification_output_invalid: '+str(error))
    return rows, errors


def compare_known_answers(plan, expected, actual, errors):
    """Only the Reviewer-authored golden rows set the expected answers."""
    import math
    specifications = {specification_key(s): s for s in plan['payload']['metrics']}
    actual_by_key = {result_key(row): row for row in actual}
    reasons = list(errors)
    if set(actual_by_key) != {result_key(row) for row in expected}:
        reasons.append('known_answer_group_mismatch')
    for row in expected:
        spec = specifications[specification_key(row)]
        found = actual_by_key.get(result_key(row))
        equal = found is not None and found['unit'] == row['unit'] and found['sample_count'] == row['sample_count']
        if equal and (row['value'] is None or found['value'] is None):
            equal = row['value'] is found['value'] and row['undefined_reason'] == found['undefined_reason']
        elif equal:
            equal = math.isclose(row['value'], found['value'], rel_tol=spec['relative_tolerance'], abs_tol=spec['absolute_tolerance'])
        if not equal:
            reasons.append('known_answer_value_mismatch: '+str(result_key(row)))
    return dict(valid=not reasons, errors=reasons)


def compare_calculation_case(plan, case, actual, errors):
    """Explain observed differences; reference answers remain Reviewer-owned.

    The legacy comparator is deliberately unchanged for frozen v1 checkers.
    Problem IDs exclude mutable case labels and script identities.
    """
    import math
    from collections import Counter
    specs = {specification_key(s): s for s in plan['payload']['metrics']}
    expected = {result_key(row): row for row in case['expected_measurements']}
    observed = {result_key(row): row for row in actual}
    diagnostics = []
    source = dict(execution_card_sha256=plan['execution_card_sha256'],
                  definitions=plan['payload'], raw_files=sorted(case['raw_files'], key=lambda r:r['path']))
    def add(kind, key=None, **details):
        identity = dict(source=source, result_key=key, kind=kind)
        diagnostics.append(dict(problem_id=hashlib.sha256(canonical_json_bytes(identity)).hexdigest(),
                                kind=kind, result_key=key, **details))
    for error in errors:
        add('execution' if error == 'verification_process_failed' else 'output_format', message=error)
    from .measurement_skills import validate_case_csv
    try:
        validate_case_csv(case, plan['payload']['raw_tables'])
    except ArtifactValidationError as error:
        add('input_format', message=str(error))
    for key, count in Counter(result_key(row) for row in actual).items():
        if count > 1:
            add('duplicate_group', key, actual_count=count)
    for key in sorted(expected.keys()-observed.keys()):
        add('missing_group', key)
    for key in sorted(observed.keys()-expected.keys()):
        add('extra_group', key)
    for key in sorted(expected.keys() & observed.keys()):
        wanted, found = expected[key], observed[key]
        spec = specs[specification_key(wanted)]
        for field in ('unit', 'sample_count'):
            if wanted[field] != found[field]:
                add(field, key, expected=wanted[field], actual=found[field])
        if wanted['value'] is None or found['value'] is None:
            if wanted['value'] is not found['value'] or wanted['undefined_reason'] != found['undefined_reason']:
                add('undefined', key, expected=wanted['value'], actual=found['value'],
                    expected_reason=wanted['undefined_reason'], actual_reason=found['undefined_reason'])
        elif not math.isclose(wanted['value'], found['value'],
                              rel_tol=spec['relative_tolerance'], abs_tol=spec['absolute_tolerance']):
            add('numeric', key, expected=wanted['value'], actual=found['value'],
                absolute_error=abs(wanted['value']-found['value']),
                absolute_tolerance=spec['absolute_tolerance'], relative_tolerance=spec['relative_tolerance'])
    # Canonical JSON data also remains stable after a Store round trip (no tuples).
    return json.loads(canonical_json_bytes(dict(valid=not diagnostics,
        errors=[d['kind']+': '+d['problem_id'] for d in diagnostics], diagnostics=diagnostics)))


def checker_comparison(checker, plan, case, rows, errors):
    if checker['schema_version'] == DIAGNOSTIC_CHECKER_SCHEMA:
        return compare_calculation_case(plan, case, rows, errors)
    return compare_known_answers(plan, case['expected_measurements'], rows, errors)


def repair_comparison(comparison):
    """Provide error locations to the generator without disclosing golden values."""
    if 'diagnostics' not in comparison:
        return comparison
    return dict(valid=comparison['valid'], errors=comparison['errors'], diagnostics=[
        {k:v for k,v in row.items() if k not in {'expected','expected_reason','absolute_error'}}
        for row in comparison['diagnostics']])


def validate_verification(value):
    separated=value.get('schema_version')=='edara.experiment-verification/v2'
    _fields(value, 'schema_version verification_id source_state_ref original_result_sha256 implementation_sha256 implementation_review_sha256 checker_sha256 measurement_plan_sha256 operation records comparison recomputed created_at'+(' checker_review_sha256 input_diagnostics output_diagnostics' if separated else ''), 'Experiment verification')
    if value['schema_version'] not in {VERIFICATION_SCHEMA,'edara.experiment-verification/v2'}:
        raise ArtifactValidationError('Unsupported verification record.')
    if separated:
        _sha(value['checker_review_sha256'],'Verification checker qualification')
        for key in ('input_diagnostics','output_diagnostics'):
            if not isinstance(value[key],list) or any(not isinstance(x,str) for x in value[key]):
                raise ArtifactValidationError('Verification diagnostics must preserve their specific failures.')
    StateRef.parse(value['source_state_ref'])
    for key in ('original_result_sha256', 'implementation_sha256', 'implementation_review_sha256', 'checker_sha256', 'measurement_plan_sha256'):
        _sha(value[key], key)
    _utc(value['created_at'], 'Verification time')
    from .isolated_experiment import validate_collected_operation
    operation = validate_collected_operation(value['operation'])
    if operation['binding']['kind'] != 'verification':
        raise ArtifactValidationError('Trial/formal operations cannot stand in for verification.')
    if not isinstance(value['records'], list) or not isinstance(value['comparison'], dict):
        raise ArtifactValidationError('Verification must preserve actual execution outputs.')
    parse_grouped_output(canonical_json_bytes(dict(schema_version=GROUPED_OUTPUT_SCHEMA, measurements=value['recomputed'])))
    body = {k: v for k, v in value.items() if k != 'verification_id'}
    if value['verification_id'] != _content_id('experiment-verification', body):
        raise ArtifactValidationError('Verification identity differs.')
    return dict(value)


CODECS = (
    ObjectCodec('research_artifact', CHECKER_SCHEMA, validate_checker, 'artifact_json'),
    ObjectCodec('research_artifact', DIAGNOSTIC_CHECKER_SCHEMA, validate_checker, 'artifact_json'),
    ObjectCodec('research_artifact', VERIFICATION_SCHEMA, validate_verification, 'artifact_json'),
    ObjectCodec('research_artifact', 'edara.experiment-verification/v2', validate_verification, 'artifact_json'),
)
