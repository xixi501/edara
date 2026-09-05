"""Offline control-state growth benchmark; never a scientific acceptance verdict."""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import sqlite3
import sys
import time
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
import edara.agent.store_v2 as store_module
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, StateUpdate, canonical_bytes
from edara.path_utils import filesystem_path
NOW = '2026-09-05T00:00:00Z'

def percentile95(samples):
    return sorted(samples)[max(0, math.ceil(len(samples) * 0.95) - 1)]

def size(root):
    return sum((path.stat().st_size for path in root.rglob('*') if path.is_file()))

def run(output: Path, counts=(24, 48, 96)):
    output = output.absolute()
    if output.is_relative_to(ROOT) or output.exists():
        raise ValueError('Benchmark requires a new directory outside the repository.')
    output.mkdir(parents=True)
    sources = {'edara/agent/store_v2.py': Path(store_module.__file__),
               'tools/state_store_v2_benchmark.py': Path(__file__)}
    binding = {label: hashlib.sha256(path.read_bytes()).hexdigest() for label, path in sources.items()}
    samples = []
    for version in ('v2',):
        for count in counts:
            with tempfile.TemporaryDirectory(prefix='fixture-', dir=output) as scratch:
                run_dir = Path(scratch) / 'run'
                commits, reads = ([], [])
                nodes = []
                store = AgentStateStoreV2.create(run_dir, codecs=[ObjectCodec('plan_node', 'fixture.plan-node/v1', lambda value: value)], validators={'fixture_only_no_scientific_authority': lambda *_args: None}, source_manifest=binding)
                try:
                    head = store.head()
                    for revision in range(1, count + 1):
                        node = {'node_id': f'node-{revision:04d}', 'capability_id': 'fixture.pending', 'dependencies': [], 'state': 'pending', 'compatibility_stage_hint': None, 'legacy_step_id': None}
                        nodes.append(node)
                        started = time.perf_counter()
                        ref = store.put_object('plan_node', {'schema_version': 'fixture.plan-node/v1', **node})
                        head = store.commit(head, CommitBatch((StateUpdate('nodes', node['node_id'], ref),)))
                        commits.append(time.perf_counter() - started)
                    for _ in range(20):
                        started = time.perf_counter()
                        store.head()
                        reads.append(time.perf_counter() - started)
                    started = time.perf_counter()
                    store.verify()
                    recovered = [{key: item for key, item in store.view().get('nodes', node['node_id']).items() if key != 'schema_version'} for node in nodes]
                    audit_seconds = time.perf_counter() - started
                    if recovered != nodes:
                        raise ValueError('Final control-state fixture differs.')
                finally:
                    store.close()
                sample = {'version': version, 'commit_count': count, 'head_p95_seconds': percentile95(reads), 'commit_p95_seconds': percentile95(commits), 'audit_seconds': audit_seconds, 'control_logical_bytes': size(run_dir), 'final_node_projection_equal': True, 'scientific_artifact_bytes': 0, 'raw_model_response_bytes': 0, 'memory_index_bytes': 0}
            samples.append(sample)
            print(json.dumps(sample), flush=True)
    v2 = [sample for sample in samples if sample['version'] == 'v2']
    ratios = [b['control_logical_bytes'] / a['control_logical_bytes'] for a, b in zip(v2, v2[1:])]
    checks = {'warm_head_p95_seconds': v2[-1]['head_p95_seconds'], 'incremental_commit_p95_seconds': v2[-1]['commit_p95_seconds'], 'maximum_control_storage_doubling_ratio': max(ratios) if ratios else None, 'workload_final_state_matches': all((sample['final_node_projection_equal'] for sample in samples))}
    report = {'schema_version': 'edara.agent-state-storage-benchmark/v2', 'source_sha256': binding, 'sqlite_version': sqlite3.sqlite_version, 'samples': samples, 'checks': checks, 'scope': 'Fixed pending-node control growth; no model calls, scientific state transitions or live pipeline.', 'feature_acceptance_verdict': 'not_run', 'scientific_validation_equivalence': 'not_established'}
    with open(filesystem_path(output / 'report.json'), 'xb') as handle:
        handle.write(canonical_bytes(report))
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    run(args.output_dir)
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
