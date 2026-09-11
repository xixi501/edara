"""Frozen mechanical coding inputs; scientific values still come from the program."""
from __future__ import annotations

from copy import deepcopy
import json

from .contracts import canonical_json_bytes
from .store_v2 import StateStoreError

MANIFEST = 'edara_contract.json'
HELPER = 'edara_contract.py'
HELPER_SOURCE = '''"""Read frozen labels; never compute or accept scientific answers."""
import itertools
import json
from pathlib import Path

CONTRACT = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))

def measurements():
    for metric in CONTRACT['metrics']:
        for group in metric['groups']:
            keys = list(group['dimensions'])
            axes = [v if isinstance(v, list) else [v] for v in group['dimensions'].values()]
            for values in itertools.product(*axes):
                yield dict(metric=metric['metric'], component=metric['component'],
                    dimensions=dict(zip(keys, values)), unit=metric['unit'],
                    sample_count=group['expected_count'])
'''


def coding_contract(bundle):
    plan = bundle['measurement_plan']
    return dict(schema_version='edara.coding-input-contract/v1',
        execution_card_sha256=bundle['execution_card_sha256'],
        measurement_plan_sha256=bundle['measurement_plan_sha256'],
        artifact_producers={r['artifact_id']: r['produced_by']
                            for r in bundle['execution_card']['expected_artifacts']},
        metrics=[{k:r[k] for k in ('metric','component','unit','groups')}
                 for r in plan['payload']['metrics']],
        raw_tables=deepcopy(plan['payload']['raw_tables']))


def contract_files(contract):
    return {MANIFEST: canonical_json_bytes(contract).decode(), HELPER: HELPER_SOURCE}


def bind_handoff(payload, contract):
    """Bind declared artifact identities, without claiming code implements a step."""
    value = deepcopy(payload)
    producers = contract['artifact_producers']
    for index,row in enumerate(value['output_bindings']):
        if any(key not in producers for key in row['artifact_ids']):
            raise StateStoreError(f'output_bindings[{index}] path={row["path"]!r} contains unknown card artifact IDs '
                f'{sorted(set(row["artifact_ids"])-set(producers))!r}. Allowed: {sorted(producers)!r}. '
                'Raw-table paths are separate requirements. For an auxiliary raw/metric file without a card artifact, '
                'use artifact_ids=[] and name its actual producing steps; do not invent new artifact IDs.')
        required = {producers[key] for key in row['artifact_ids']}
        # Empty artifact lists describe auxiliary files; their steps remain explicit.
        if required:
            row['step_ids'] = sorted(required)
    return value


def validate_trial_groups(raw, plan):
    """Cheap interface check on aggregate output; never numerical verification."""
    from .grouped_measurements import parse_grouped_output, result_key, expanded_groups
    from edara.errors import ArtifactValidationError
    try:
        rows = parse_grouped_output(raw)
    except (ArtifactValidationError, ValueError, TypeError) as error:
        return dict(valid=False, errors=[str(error)])
    expected = {result_key(dict(spec, **group)): (spec['unit'], group['expected_count'])
                for spec in plan['payload']['metrics'] for group in expanded_groups(spec['groups'])}
    actual = {result_key(row): row for row in rows}
    missing, extra = set(expected)-set(actual), set(actual)-set(expected)
    metadata = [key for key in set(expected)&set(actual)
                if (actual[key]['unit'], actual[key]['sample_count']) != expected[key]]
    return dict(valid=not (missing or extra or metadata),
        missing_count=len(missing), extra_count=len(extra), metadata_error_count=len(metadata),
        missing_examples=sorted(missing)[:5], extra_examples=sorted(extra)[:5],
        instruction='Use edara_contract.measurements() frozen string labels and declared units/counts; '
                    'calculate values from actual samples. This checks identity only, not scientific correctness.')
