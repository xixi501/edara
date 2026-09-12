"""Scientific review inputs without duplicated case bytes or container journals."""
from __future__ import annotations

from copy import deepcopy
import base64
import hashlib
import json

from edara.errors import ArtifactValidationError

from .contracts import canonical_json_bytes


SCHEMA = 'edara.experiment-review-input/v1'


def _digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _operation(operation):
    # Execution integrity is checked by the domain validator. The reviewer
    # still sees the actual exit, errors, resources and output identities.
    result = operation.get('result')
    return dict(binding_sha256=operation['binding_sha256'], state=operation['state'],
        result=None if result is None else {k: result[k] for k in
            ('exit_code', 'error', 'oom_killed', 'source_unchanged', 'output_files')})



def project_review_inputs(inputs):
    """Keep all scientific cases and calculations; reference exact duplicates.

    This function is shared by request generation and native response
    validation. Canonical artifacts remain unchanged in the Store.
    """
    if inputs.get('measurement_plan') is None:
        return inputs
    result = deepcopy(inputs)
    result['review_context'] = dict(schema_version=SCHEMA,
        source_sha256={k: _digest(v) for k, v in inputs.items()
                       if isinstance(v, dict)})
    card, plan = result['execution_card'], result.get('experiment_plan')
    if plan is not None:
        shared = [k for k in card if k in plan and card[k] == plan[k]
                  and isinstance(card[k], (dict, list))]
        for key in shared:
            del card[key]
        if shared:
            card['fields_from_experiment_plan'] = shared
    review = result.get('measurement_review')
    if review is not None:
        raw_files = {}
        for case in review['validation_cases']:
            refs = []
            for row in case['raw_files']:
                key = _digest(row)
                raw_files.setdefault(key, row)
                refs.append(key)
            case['raw_file_refs'] = refs
            del case['raw_files']
        review['raw_files_by_ref'] = raw_files
    checker = result.get('checker')
    if checker is not None:
        operations = {}
        for run in checker['validation_runs']:
            operation = run.pop('operation')
            key = operation['binding_sha256']
            operations.setdefault(key, _operation(operation))
            run['operation_ref'] = key
            # These are byte locators, not measured values. The output hashes
            # are already present in the bound operation's output manifest.
            run.pop('records', None)
        checker['operations_by_ref'] = operations
    verification = result.get('verification')
    if verification is not None and 'operation' in verification:
        verification['operation'] = _operation(verification['operation'])
    return result


INPUT_GUIDANCE = (
    'review_context binds this lossless scientific projection to the stored artifacts. '
    'execution_card.fields_from_experiment_plan are identical fields read from experiment_plan. '
    'Resolve each validation case raw_file_refs through measurement_review.raw_files_by_ref; '
    'all case inputs, derivations and expected values remain present. '
    'Resolve checker operation_ref through operations_by_ref. Full container journals remain '
    'in the bound Store; their operational metadata is not a scientific premise. '
    'Check the actual formulas and complete case coverage, not just the comparison.valid flags.'
)

RESULT_PART_INPUT_LIMIT = 180_000
PARTITIONED_RESULT_SCHEMA = 'edara.experiment-result-review/v2'


def result_review_inputs(call, read, read_blob):
    """Read the same fixed result materials for the Skill and native validator."""
    result = read(call['inputs']['experiment_result_sha256'])
    attempt = read(result['attempt_sha256'])
    def log(name):
        # read_blob accepts an artifact digest here; the caller resolves its fixed-view ref.
        return read_blob(attempt[name + '_sha256']).decode('utf-8', errors='replace')
    return dict(execution_card=read(call['inputs']['execution_card_sha256']), result=result,
        stdout_status=log('stdout'), stderr_status=log('stderr'),
        measurement_plan=read(result['measurement_plan_sha256']),
        verification=None if result['verification_sha256'] is None else read(result['verification_sha256']))


def _result_tables(inputs):
    result = inputs['result']
    tables = {'result.measurements': result['measurements'], 'result.metric_checks': result['metric_checks']}
    verification = inputs.get('verification')
    if verification is not None:
        tables.update({'verification.recomputed': verification['recomputed'],
                       'verification.comparison.checks': verification['comparison']['checks']})
    return tables


def _set_table(inputs, path, value):
    target = inputs
    names = path.split('.')
    for name in names[:-1]:
        target = target[name]
    target[names[-1]] = value


def _column_table(rows):
    """Consecutive equal-shaped rows, with exact constants and literal column arrays."""
    groups = []
    for row in rows:
        shape = (tuple(row), tuple(row.get('dimensions', {})), row.get('metric'), row.get('component'))
        if not groups or groups[-1][0] != shape:
            groups.append((shape, []))
        groups[-1][1].append(row)
    encoded = []
    for (fields, dimensions, _, _), group in groups:
        constants, columns = {}, {}
        for field in fields:
            if field == 'dimensions':
                continue
            values = [row[field] for row in group]
            if all(canonical_json_bytes(v) == canonical_json_bytes(values[0]) for v in values):
                constants[field] = values[0]
            else:
                columns[field] = values
        dimension_constants, dimension_columns = {}, {}
        for field in dimensions:
            values = [row['dimensions'][field] for row in group]
            if all(canonical_json_bytes(v) == canonical_json_bytes(values[0]) for v in values):
                dimension_constants[field] = values[0]
            else:
                dimension_columns[field] = values
        encoded.append(dict(count=len(group), constants=constants, columns=columns,
            has_dimensions='dimensions' in fields,
            dimension_constants=dimension_constants, dimension_columns=dimension_columns))
    return dict(encoding='literal-columns/v1', groups=encoded)


def expand_result_table(table, columns=None):
    """Audit/test reconstruction only; no generated code or arithmetic is executed."""
    rows = []
    def values(value):
        return columns[value['values_ref']] if isinstance(value, dict) and 'values_ref' in value else value
    for group in table['groups']:
        for index in range(group['count']):
            row = {**deepcopy(group['constants']),
                   **{key: deepcopy(values(column)[index]) for key, column in group['columns'].items()}}
            if group['has_dimensions']:
                row['dimensions'] = {**deepcopy(group['dimension_constants']),
                    **{key: deepcopy(values(column)[index]) for key, column in group['dimension_columns'].items()}}
            rows.append(row)
    return rows


def _result_identity(row):
    return _digest({key: row.get(key) for key in ('metric', 'component', 'dimensions')})


def _result_projection(inputs, selected):
    projected = project_review_inputs(inputs)
    for path, rows in _result_tables(inputs).items():
        positions = [i for i, row in enumerate(rows) if _result_identity(row) in selected]
        table = _column_table([rows[i] for i in positions])
        table['source_row_indices'] = positions
        _set_table(projected, path, table)
    # Repeated literal arrays (axes, row positions, or identical values) are
    # stored once. Near-equal floats never share a column.
    occurrences = {}
    for table in _result_tables(projected).values():
        holders = [(table, 'source_row_indices')]
        for group in table['groups']:
            holders.extend((group[name], key) for name in ('columns', 'dimension_columns') for key in group[name])
        for holder, key in holders:
            raw = canonical_json_bytes(holder[key])
            if len(raw) > 64:
                occurrences.setdefault(raw, []).append((holder, key))
    shared = {}
    for locations in occurrences.values():
        if len(locations) > 1:
            name = 'column-' + str(len(shared))
            shared[name] = locations[0][0][locations[0][1]]
            for holder, key in locations:
                holder[key] = dict(values_ref=name)
    projected['result_columns'] = shared
    return projected


def result_review_parts(inputs, *, input_limit=RESULT_PART_INPUT_LIMIT):
    """Cover every result identity; split large families without dropping any numeric row."""
    tables = _result_tables(inputs)
    families, all_ids = {}, []
    for rows in tables.values():
        for row in rows:
            identity = _result_identity(row)
            family = (row.get('metric'), row.get('component'))
            members = families.setdefault(family, [])
            if identity not in members:
                members.append(identity)
                all_ids.append(identity)
    all_ids = list(dict.fromkeys(all_ids))
    coverage = dict(table_sha256={k: _digest(v) for k, v in tables.items()},
                    row_counts={k: len(v) for k, v in tables.items()}, identity_count=len(all_ids))
    def select(ids):
        part = _result_projection(inputs, set(ids))
        part['result_partition'] = dict(stage='part', coverage=coverage,
            selected_identity_sha256=_digest(ids), selected_identity_count=len(ids))
        return part
    batches, current = [], []
    def bounded(ids):
        if len(canonical_json_bytes(select(ids))) <= input_limit - 256:
            return [ids]
        if len(ids) <= 1:
            raise ArtifactValidationError('One result review group exceeds the input budget.')
        middle = len(ids) // 2
        return bounded(ids[:middle]) + bounded(ids[middle:])
    for family in families.values():
        for group in bounded(family):
            if current and len(canonical_json_bytes(select(current + group))) > input_limit - 256:
                batches.append(current)
                current = []
            current += group
    if current or not batches:
        batches.append(current)
    parts = [select(ids) for ids in batches]
    for index, part in enumerate(parts):
        part['result_partition'].update(index=index, total=len(parts),
            stage='complete' if len(parts) == 1 else 'part')
    return parts


def validate_result_review_payload(payload, *, execution_validity, verification_status=None):
    if (not isinstance(payload, dict) or set(payload) != {'verdict', 'findings', 'limitations'}
            or payload['verdict'] not in {'supports', 'fails', 'inconclusive', 'execution_invalid'}
            or not isinstance(payload['findings'], list) or not payload['findings']
            or not isinstance(payload['limitations'], list)
            or any(not isinstance(v, str) or not v.strip() for key in ('findings', 'limitations') for v in payload[key])):
        raise ArtifactValidationError('Result reviewer output fields or findings differ.')
    if execution_validity == 'invalid' and payload['verdict'] != 'execution_invalid':
        raise ArtifactValidationError('Invalid execution requires execution_invalid, not a scientific conclusion.')
    if (verification_status is not None and verification_status != 'consistent'
            and payload['verdict'] in {'supports', 'fails'}):
        raise ArtifactValidationError('Unresolved key calculations cannot support or refute the scientific claim.')
    return payload


def result_review_summary(inputs, parts, payloads, *, input_limit=RESULT_PART_INPUT_LIMIT):
    """Final judgment sees all decision values and dependencies, all failures, and all part findings."""
    if len(parts) <= 1 or len(payloads) != len(parts):
        raise ArtifactValidationError('Result synthesis requires all bound part judgments.')
    for payload in payloads:
        validate_result_review_payload(payload, execution_validity=inputs['result']['execution_validity'],
            verification_status=inputs['result'].get('verification_status'))
    plan = inputs['measurement_plan']['payload']
    metrics = {r['metric'] + '::' + r['component']: r for r in plan['metrics']}
    required = {key for key, row in metrics.items() if row['purpose'] != 'descriptive'}
    required.update(key for rule in plan['decision_rules'] for key in rule['required_metrics'])
    while True:
        expanded = required | {key for item in required for key in metrics.get(item, {}).get('depends_on', [])}
        if expanded == required:
            break
        required = expanded
    selected = set()
    for rows in _result_tables(inputs).values():
        for row in rows:
            key = str(row.get('metric')) + '::' + str(row.get('component'))
            abnormal = row.get('status') not in {None, 'verified', 'not_checked'} or row.get('undefined_reason') is not None
            if key in required or key not in metrics or abnormal:
                selected.add(_result_identity(row))
    summary = _result_projection(inputs, selected)
    summary['result_partition'] = dict(stage='synthesis', total=len(parts),
        coverage=parts[0]['result_partition']['coverage'], required_metric_components=sorted(required),
        parts=[dict(index=i, input_sha256=_digest(part), interpretation=payload)
               for i, (part, payload) in enumerate(zip(parts, payloads))],
        descriptive_detail='All rows were interpreted in the bound parts; only non-decision descriptive rows are referenced here.')
    if len(canonical_json_bytes(summary)) > input_limit:
        raise ArtifactValidationError('Complete cross-group result interpretation exceeds the input budget.')
    return summary


def result_review_call_bound(measurement_plan, execution_card):
    """Pre-data cost sizing only, through the same partitioner; never a scientific artifact.

    Size every frozen output group with independently differing long numeric
    representations and full comparisons, including descriptive recomputation.
    Actual data later replaces this estimate when reserving remaining calls.
    """
    from .grouped_measurements import expanded_groups, critical_specifications, specification_key
    import math
    payload = measurement_plan['payload']
    critical = critical_specifications(payload)
    rows, checked, checks = [], [], []
    for spec in payload['metrics']:
        for group in expanded_groups(spec['groups']):
            value = (1.2345678901234567 + len(rows) / 100000) * 1e200
            independent = math.nextafter(value, math.inf)
            row = dict(metric=spec['metric'], component=spec['component'], dimensions=group['dimensions'],
                value=value, unit=spec['unit'], sample_count=group['expected_count'], undefined_reason=None,
                source_file='cost-sizing-only.json')
            rows.append(row)
            checked.append({**{k:v for k,v in row.items() if k!='source_file'}, 'value': independent})
            checks.append(dict(metric=spec['metric'], component=spec['component'], dimensions=group['dimensions'],
                required=specification_key(spec) in critical, status='verified',
                reason='Cost sizing: independently represented numbers, not observed measurements.',
                reported_value=value, recomputed_value=independent))
    # Independently produced tables need not use the same row order. Avoid
    # under-reserving because cost-only arrays accidentally share every axis.
    checked = list(reversed(checked))
    checks = checks[len(checks)//3:] + checks[:len(checks)//3]
    inputs = dict(execution_card=execution_card, measurement_plan=measurement_plan,
        result=dict(cost_sizing_only=True, measurements=rows, metric_checks=checks,
                    execution_validity='unverified', audit_metadata_allowance='x'*8192),
        verification=dict(cost_sizing_only=True, recomputed=checked,
                          comparison=dict(checks=checks, errors=[])), stdout_status='', stderr_status='')
    count = len(result_review_parts(inputs))
    return count + (count > 1)


RESULT_INPUT_GUIDANCE = (
    'Tables use literal-columns/v1: each group has count rows; constants apply to every row and each '
    'columns array supplies that field at the same row index. dimension_constants/dimension_columns work '
    'the same way inside dimensions; source_row_indices records the unchanged original order. '
    'An array represented as {values_ref: name} is read from result_columns[name], byte-for-byte identical. '
    'Preserve units, undefined values and precision. '
    'A part covers only its explicitly selected rows; interpret them without claiming the whole experiment passed. '
    'Keep part findings concise and specific to the supplied groups; do not repeat the full design or rules. '
    'For synthesis, read all supplied decision/dependency values, failure diagnostics, original decision rules '
    'and every part interpretation. Do not vote across parts or discard negative or inconclusive findings. '
    'Referenced descriptive rows remain fully preserved in those earlier bound parts.'
)

PARTITIONED_REVIEW_SCHEMA = 'edara.experiment-implementation-review/v3'
PART_INPUT_LIMIT = 205_000


def implementation_review_inputs(call, read, read_blob):
    """Resolve current review content from stored bytes, including bounded trial diagnostics."""
    from .store_v2 import ObjectRef
    inputs = call['inputs']
    implementation = read(inputs['implementation_sha256'])
    checker = read(inputs['checker_sha256']) if 'checker_sha256' in inputs else None
    def sources(rows):
        result = []
        for row in rows:
            ref = ObjectRef.parse(row['object_ref'])
            try:
                content = read_blob(ref).decode('utf-8')
            except UnicodeDecodeError:
                continue
            result.append(dict(path=row['path'], sha256=ref.sha256, content=content))
        return result
    trials = []
    historical = set()
    for turn in implementation['coding_rounds']:
        for row in turn['records']:
            if row['path'] != 'request.json':
                continue
            request_ref = ObjectRef.parse(row['object_ref'])
            request = json.loads(read_blob(request_ref))
            trial_sources = request.get('bundle', {}).get('coding_draft', {}).get('trial_sources', [])
            for source in trial_sources:
                from .experiment_continuation import validate_trial_source
                validate_trial_source(source)
                identity = _digest(source)
                if identity in historical:
                    continue
                historical.add(identity)
                original_turn = next(r for r in source['source_implementation']['value']['coding_rounds']
                                     if r['round'] == source['round'])
                trials.append(dict(source_kind='historical_trial', source_state_ref=source['source_state_ref'],
                    source_implementation_ref=source['source_implementation']['ref'],
                    source_code_identity=source['source_code_identity'], source_files=original_turn['source_files'],
                    request_ref=request_ref.as_dict(), operation=_operation(source['operation']),
                    diagnostics=[dict(path=f['path'], sha256=f['sha256'],
                        value=json.loads(base64.b64decode(f['content_base64'], validate=True))) for f in source['files']],
                    diagnostic_status='available', scientific_status='unreviewed_historical_trial_output'))
        operation = turn.get('trial')
        if operation is None:
            continue
        files = {r['path']: r for r in operation['result']['output_files']}
        diagnostics = []
        for row in turn['records']:
            if not row['path'].startswith('trial/outputs/'):
                continue
            path = row['path'].removeprefix('trial/outputs/')
            ref = ObjectRef.parse(row['object_ref'])
            if path not in files or files[path]['sha256'] != ref.sha256:
                raise ArtifactValidationError('Trial diagnostic differs from its collected output.')
            raw = read_blob(ref)
            diagnostics.append(dict(path=path, object_ref=ref.as_dict(), value=json.loads(raw)))
        trials.append(dict(source_kind='current_coding_trial', source_files=turn['source_files'],
            operation=_operation(operation), diagnostics=diagnostics,
            diagnostic_status='available' if diagnostics else 'not_recorded_in_this_implementation',
            scientific_status='unreviewed_trial_output'))
    result = dict(execution_card=read(inputs['execution_card_sha256']),
        experiment_plan=read(inputs['experiment_plan_sha256']), method=read(inputs['method_sha256']),
        implementation=implementation, source_files=sources(implementation['source_artifacts']),
        measurement_plan=read(implementation['measurement_plan_sha256']),trial_diagnostics=trials)
    if checker is not None:
        result.update(measurement_review=read(checker['measurement_review_sha256']),checker=checker,
            checker_source_files=sources(checker['source_artifacts']))
    else:
        result['definition_review']=read(inputs['definition_review_sha256'])
        result['implementation']={k:v for k,v in implementation.items() if k!='coding_rounds'}
        result['implementation']['coding_record_sha256']=_digest(implementation)
    return result


def implementation_review_parts(inputs, *, input_limit=PART_INPUT_LIMIT):
    """Partition whole cases; every part retains the complete scientific design and both code bases."""
    projected = project_review_inputs(inputs)
    cases = projected['measurement_review']['validation_cases']
    ids = [case['case_id'] for case in cases]
    if not ids or len(ids) != len(set(ids)):
        raise ArtifactValidationError('Implementation review requires uniquely identified cases.')
    runs = projected['checker']['validation_runs']
    if {run['case_id'] for run in runs} != set(ids) or len(runs) != len(ids):
        raise ArtifactValidationError('Implementation review checker coverage differs from its cases.')
    def select(selected):
        part = deepcopy(projected)
        review, checker = part['measurement_review'], part['checker']
        review['validation_cases'] = [c for c in cases if c['case_id'] in selected]
        raw_keys = {key for c in review['validation_cases'] for key in c['raw_file_refs']}
        review['raw_files_by_ref'] = {k:v for k,v in review['raw_files_by_ref'].items() if k in raw_keys}
        checker['validation_runs'] = [r for r in runs if r['case_id'] in selected]
        op_keys = {r['operation_ref'] for r in checker['validation_runs']}
        checker['operations_by_ref'] = {k:v for k,v in checker['operations_by_ref'].items() if k in op_keys}
        part['review_partition'] = dict(all_case_ids=ids, case_ids=list(selected),
            coverage_sha256=_digest(ids), input_limit=input_limit)
        return part
    # Keep each original calculation group together where possible. A group
    # larger than the input budget can span parts, but an individual case cannot.
    groups = []
    for case in cases:
        key = case['case_id'].split(':', 1)[0]
        if not groups or groups[-1][0] != key:
            groups.append((key, []))
        groups[-1][1].append(case['case_id'])
    batches, current = [], []
    for _, group in groups:
        if len(canonical_json_bytes(select(current + group))) <= input_limit - 128:
            current += group
            continue
        if current:
            batches.append(current)
            current = []
        for case_id in group:
            if len(canonical_json_bytes(select(current + [case_id]))) > input_limit - 128:
                if not current:
                    raise ArtifactValidationError('One complete implementation review case exceeds the input budget.')
                batches.append(current)
                current = []
            if len(canonical_json_bytes(select([case_id]))) > input_limit - 128:
                raise ArtifactValidationError('One complete implementation review case exceeds the input budget.')
            current.append(case_id)
    if current:
        batches.append(current)
    parts = [select(batch) for batch in batches]
    for index, part in enumerate(parts):
        part['review_partition'].update(index=index, total=len(parts))
    return parts


def validate_implementation_review_payload(payload):
    if not isinstance(payload, dict) or set(payload) != {'verdict', 'issues'}:
        raise ArtifactValidationError('Implementation reviewer output fields differ.')
    if payload['verdict'] not in {'accepted', 'revision_required'} or not isinstance(payload['issues'], list):
        raise ArtifactValidationError('Implementation reviewer verdict is invalid.')
    for issue in payload['issues']:
        if (not isinstance(issue, dict) or set(issue) != {'code', 'message', 'scientific_change', 'paths'}
                or not all(isinstance(issue[k], str) and issue[k].strip() for k in ('code', 'message'))
                or not isinstance(issue['scientific_change'], bool)
                or not isinstance(issue['paths'], list) or not all(isinstance(p, str) and p for p in issue['paths'])):
            raise ArtifactValidationError('Implementation reviewer issue fields differ.')
    if (payload['verdict'] == 'accepted') != (not payload['issues']):
        raise ArtifactValidationError('Implementation reviewer verdict contradicts its issues.')
    return payload


def merge_implementation_reviews(parts, payloads):
    if not payloads or len(payloads) > len(parts):
        raise ArtifactValidationError('Implementation review response coverage is incomplete.')
    for payload in payloads:
        validate_implementation_review_payload(payload)
    rejected = [p for p in payloads if p['verdict'] != 'accepted']
    if rejected:
        if len(rejected) != 1 or payloads[-1] is not rejected[0]:
            raise ArtifactValidationError('Implementation review must stop at its first rejection.')
        return dict(verdict='revision_required', issues=rejected[0]['issues'])
    if len(payloads) != len(parts):
        raise ArtifactValidationError('Implementation acceptance omits review parts.')
    return dict(verdict='accepted', issues=[])
