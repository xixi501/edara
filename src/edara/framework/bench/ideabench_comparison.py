"""Frozen development subset and two arms; no second execution controller."""
import json
from pathlib import Path

from .ideabench import BATCH_SCHEMA, REVISION, load_case, publish
from ..domain.contracts import FrameworkError
from ..execution.store import digest

SCHEMA = 'ideabench-comparison/v1'


def prepare_comparison(batch, output, ordinals, *, prior_consumed_microusd, total_cap_microusd=100_000_000):
    batch, output = Path(batch), Path(output)
    original = json.loads((batch/'manifest.json').read_text())
    if (original.get('schema_version') != BATCH_SCHEMA or original.get('revision') != REVISION
            or not ordinals or len(ordinals) != len(set(ordinals)) or len(ordinals) > 12
            or any(type(n) is not int or not 1 <= n <= len(original['cases']) for n in ordinals)):
        raise FrameworkError('benchmark_sample_invalid', 'An explicit unique subset of the pinned development batch is required')
    n = len(ordinals)
    budgets = {'generation_per_case': 7_000_000, 'generation_total': n*7_000_000,
        'direct_per_case': 1_000_000, 'direct_total': n*1_000_000,
        'judge_per_candidate': 500_000, 'evaluation_per_arm': n*500_000,
        'evaluation_total': n*1_000_000, 'calibration': 2_000_000}
    committed = budgets['generation_total']+budgets['direct_total']+budgets['evaluation_total']+budgets['calibration']
    if (type(prior_consumed_microusd) is not int or type(total_cap_microusd) is not int
            or prior_consumed_microusd < 0 or prior_consumed_microusd+committed > total_cap_microusd):
        raise FrameworkError('benchmark_budget_invalid', 'Prior settled costs and holds plus all new caps exceed authorization')
    entries, materials = [], []
    for ordinal in ordinals:
        entry = original['cases'][ordinal-1]
        case = load_case(batch/'public'/(entry['case_id']+'.json'))
        gold = json.loads((batch/'private'/(entry['case_id']+'.json')).read_text())
        if digest(case) != entry['sha256'] or gold['public_case_sha256'] != entry['sha256']:
            raise FrameworkError('benchmark_input_changed', 'Frozen public/private case binding differs')
        entries.append({**entry, 'original_ordinal': ordinal}); materials.append((case, gold))
    manifest = {**original, 'cases': entries, 'planned_denominator': n,
        'parent_manifest_sha256': digest(original), 'comparison_scope': 'development_whole_system_vs_direct',
        'budget_microusd': {'generation_per_case': 7_000_000, 'generation_total': n*7_000_000,
                            'evaluation': budgets['evaluation_per_arm'], 'total': total_cap_microusd}}
    comparison = {'schema_version': SCHEMA, 'revision': REVISION, 'split': 'development', 'num_hyp': 1,
        'manifest_sha256': digest(manifest), 'ordinals': ordinals, 'arms': ['system', 'direct'],
        'planned_per_arm': n, 'budgets': budgets, 'prior_consumed_microusd': prior_consumed_microusd,
        'total_cap_microusd': total_cap_microusd, 'unallocated_microusd': total_cap_microusd-prior_consumed_microusd-committed,
        'comparison': 'Same initial public references and task; full system retains supplementary retrieval. No component-effect claim.'}
    publish(output/'comparison.json', comparison)
    publish(output/'manifest.json', manifest)
    for case, gold in materials:
        publish(output/'public'/(case['case_id']+'.json'), case)
        publish(output/'private'/(case['case_id']+'.json'), gold)
    return comparison
