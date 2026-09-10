"""Independent scalar checks over original CSV measurements, without candidate imports."""
from __future__ import annotations

import csv
import hashlib
import io
import math

from edara.errors import ArtifactValidationError


CHECK_SCHEMA = 'edara.experiment-metric-recalculation/v1'
REDUCTIONS = {'mean', 'sum', 'min', 'max', 'count', 'mean_difference', 'mae', 'rmse'}


def validate_metric_spec(value):
    from .container_execution import relative_file
    fields = {'metric', 'raw_file', 'column', 'reference_column', 'reduction',
              'unit', 'expected_count', 'where', 'absolute_tolerance', 'relative_tolerance'}
    if not isinstance(value, dict) or set(value) != fields:
        raise ArtifactValidationError('Independent metric specification fields differ.')
    for name in ('metric','column','unit'):
        if not isinstance(value[name], str) or not value[name]:
            raise ArtifactValidationError('Independent metric identity, column and unit are required.')
    relative_file(value['raw_file'])
    if not isinstance(value['reduction'], str) or value['reduction'] not in REDUCTIONS:
        raise ArtifactValidationError('Independent metric reduction is unsupported; it needs an explicit checker.')
    paired = value['reduction'] in {'mean_difference','mae','rmse'}
    if paired and not (isinstance(value['reference_column'], str) and bool(value['reference_column'])):
        raise ArtifactValidationError(
            f"{value['reduction']} requires a nonempty reference_column naming the paired raw CSV values; "
            'a zero reference must be an explicit CSV column, not null.')
    if not paired and value['reference_column'] is not None:
        raise ArtifactValidationError('Unpaired metrics cannot silently ignore a reference column.')
    if type(value['expected_count']) is not int or value['expected_count'] <= 0:
        raise ArtifactValidationError('Metric sample count must come from the reviewed design.')
    if (not isinstance(value['where'], dict) or any(not isinstance(k,str) or not isinstance(v,str)
                                                   for k,v in value['where'].items())):
        raise ArtifactValidationError('Metric filters must name exact CSV column values.')
    for name in ('absolute_tolerance','relative_tolerance'):
        if (type(value[name]) not in {int,float} or not math.isfinite(value[name]) or value[name] < 0):
            raise ArtifactValidationError('Metric tolerance must be finite and nonnegative.')
    return value


def recompute_metric(spec, raw_bytes, reported):
    spec = validate_metric_spec(spec)
    result = dict(schema_version=CHECK_SCHEMA, specification=spec,
                  raw_sha256=hashlib.sha256(raw_bytes).hexdigest(), reported=reported,
                  recomputed=None, sample_count=0, status='invalid', reason=None)
    try:
        reader = csv.DictReader(io.StringIO(raw_bytes.decode('utf-8-sig'), newline=''))
        fields = reader.fieldnames or []
        required = {spec['column'], *spec['where']}
        if spec['reference_column'] is not None:
            required.add(spec['reference_column'])
        if len(set(fields)) != len(fields) or not required <= set(fields):
            raise ValueError('Raw CSV columns are missing or ambiguous.')
        values = []
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError('Raw CSV row has missing or extra cells.')
            if any(row[key] != val for key,val in spec['where'].items()):
                continue
            value = float(row[spec['column']])
            if not math.isfinite(value):
                raise ValueError('Raw measurement is not finite.')
            if spec['reference_column'] is not None:
                reference = float(row[spec['reference_column']])
                if not math.isfinite(reference):
                    raise ValueError('Raw reference measurement is not finite.')
                value -= reference
            if spec['reduction'] == 'mae':
                value = abs(value)
            elif spec['reduction'] == 'rmse':
                value *= value
            values.append(value)
        result['sample_count'] = len(values)
        if len(values) != spec['expected_count']:
            raise ValueError('Raw sample count differs from the reviewed metric specification.')
        kind = spec['reduction']
        total = math.fsum(values)
        computed = (len(values) if kind == 'count' else min(values) if kind == 'min'
                    else max(values) if kind == 'max' else total if kind == 'sum'
                    else math.sqrt(total / len(values)) if kind == 'rmse' else total / len(values))
        if not math.isfinite(computed):
            raise ValueError('Recomputed metric is not finite.')
        result['recomputed'] = computed
        if (not isinstance(reported, dict) or set(reported) != {'metric','value','unit'}
                or reported['metric'] != spec['metric'] or reported['unit'] != spec['unit']
                or type(reported['value']) not in {int,float} or not math.isfinite(reported['value'])):
            raise ValueError('Reported metric identity, unit or numeric value differs.')
        result['status'] = ('verified' if math.isclose(computed, reported['value'],
            abs_tol=spec['absolute_tolerance'], rel_tol=spec['relative_tolerance']) else 'mismatch')
        result['reason'] = 'Independent calculation agrees.' if result['status']=='verified' else 'Reported aggregate differs from raw measurements.'
    except (ValueError, UnicodeError, OverflowError, csv.Error) as error:
        result['reason'] = str(error)
    return result
