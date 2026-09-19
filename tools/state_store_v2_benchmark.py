"""Offline control and research-history growth; never scientific acceptance."""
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

def research_workload(output, counts):
    """Real contracts and journaled fake reviews; fixed sources, growing review history."""
    from unittest.mock import patch
    sys.path.insert(0, str(ROOT / 'tests'))
    import evidence_fixture as fixture
    from test_agent_research_memory import FixtureEncoder
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.plan_state import read_plan
    from edara.agent.research_context import request_token_upper_bound
    from edara.agent.research_memory import ResearchMemoryIndex, MemoryQuery, build_context_capsule
    from edara.agent.research_memory_sources import DerivedMemorySources
    from edara.agent.store_v2 import ObjectRef, StateReadView
    from edara.agent.task_state import read_task_root
    counts = tuple(sorted(set(counts)))
    if not counts or counts[0] < 1:
        raise ValueError('Research review counts must be positive.')
    samples = []
    with tempfile.TemporaryDirectory(prefix='research-', dir=output) as scratch:
        root = Path(scratch) / 'run'
        initialize = fixture.initialize_task
        def initialize_budget(store, task):
            auth = json.loads(store.read_blob(ObjectRef.parse(task['budget_capsule'])))
            auth['roles']['scientific_reviewer'].update(max_calls=counts[-1] + 1,
                max_input_tokens=40000 * (counts[-1] + 1), max_output_tokens=100 * (counts[-1] + 1))
            task['budget_capsule'] = store.put_blob('run_capsule', fixture.CAPSULE_SCHEMA, canonical_bytes(auth)).as_dict()
            task['hard_budget'].update(max_model_calls=counts[-1] + 1, max_plan_nodes=100 + counts[-1] * 5,
                max_input_tokens=40000 * (counts[-1] + 2), max_output_tokens=100 * (counts[-1] + 2))
            initialize(store, task)
        with fixture.open_store(root, create=True) as store:
            with patch.object(fixture, 'initialize_task', initialize_budget):
                registry, reviewer, _ = fixture.setup(store, initialize=True)
            fixture.execute(store, *fixture.until_review(store, registry, reviewer), reviewer)
            executions = read_skill_executions(store.view())
            statement = next(e['skill_invocation'] for e in executions
                             if e['skill_invocation']['capability_id'] == 'evidence.statement.extract')
            relation = executions[-1]['skill_invocation']
            dependencies = next(n['dependencies'] for n in read_plan(store.view())['nodes']
                                if n['node_id'] == statement['plan_node_id'])
            proposer = registry.resolve('evidence.statement.extract').proposer
            extract = proposer.extract_statements
            def varied_statements(**kwargs):
                batches = extract(**kwargs)
                for batch in batches:
                    for row in batch.rows:
                        row['statement'] += ' Synthetic assessment iteration ' + str(iteration) + '.'
                return batches
            proposer.extract_statements = varied_statements
            sources = DerivedMemorySources(Path(scratch) / 'index.sqlite3')
            encoder = FixtureEncoder()
            scope = read_task_root(store.view())['task_id']
            reads = []
            read = StateReadView.read_object
            def tracked(view, ref):
                reads.append(ref.size_bytes)
                return read(view, ref)
            def refresh():
                reads.clear()
                encoded = len(encoder.seen)
                started = time.perf_counter()
                with patch.object(StateReadView, 'read_object', tracked):
                    chunks = sources.synchronize(store.view(), chunk_spans=lambda text: [(0, len(text))])
                    index = ResearchMemoryIndex.from_sources(store.view(), sources, role='policy', research_scope=scope,
                        encoder=encoder, mode='hybrid', source_sha256s=set(sources.catalog()))
                    result = index.query(MemoryQuery(store.head(), 'policy', scope, 'correction stability boundary'))
                    capsule = build_context_capsule(result, instructions='Inspect the fixed synthetic evidence.',
                        model_identity=fixture.IDENTITY, count_tokens=request_token_upper_bound,
                        tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'}, request_token_limit=8000,
                        request_prompt='Inspect the bounded correction observations.', capture_sources=True)
                return dict(seconds=time.perf_counter()-started, object_reads=len(reads), read_bytes=sum(reads),
                    new_chunks=chunks, encoded_texts=len(encoder.seen)-encoded,
                    request_units=capsule['token_count'], retrieval_units=capsule['retrieval_token_count']), result
            try:
                for iteration in range(1, counts[-1] + 1):
                    started = time.perf_counter()
                    if iteration > 1:
                        node = fixture.fixed_node('benchmark-statement-' + str(iteration),
                                                  'evidence.statement.extract', dependencies)
                        node['state'] = 'ready'
                        fixture.add_nodes(store, [node])
                        result, _ = fixture.execute_node(store, registry, reviewer, node['node_id'], inputs=statement['inputs'])
                        review_node = fixture.fixed_node('benchmark-review-' + str(iteration),
                                                         'evidence.relation.review', [node['node_id']])
                        review_node['state'] = 'ready'
                        fixture.add_nodes(store, [review_node])
                        fixture.execute_node(store, registry, reviewer, review_node['node_id'],
                            inputs={**relation['inputs'], 'statement_index_sha256':result['outputs']['statement_index_sha256']})
                    execution_seconds = time.perf_counter() - started
                    incremental, expected = refresh()
                    if iteration not in counts:
                        continue
                    unchanged, _ = refresh()
                    started = time.perf_counter()
                    audit = store.verify()
                    audit_seconds = time.perf_counter() - started
                    started = time.perf_counter()
                    with AgentStateStoreV2.open(root, codecs=fixture.CODECS, validators=fixture.VALIDATORS) as reopened:
                        assert reopened.head() == store.head()
                    reopen_seconds = time.perf_counter() - started
                    rebuilt = DerivedMemorySources()
                    try:
                        rebuilt.synchronize(store.view(), chunk_spans=lambda text: [(0, len(text))])
                        actual = ResearchMemoryIndex.from_sources(store.view(), rebuilt, role='policy', research_scope=scope,
                            encoder=FixtureEncoder(), mode='hybrid', source_sha256s=set(rebuilt.catalog())).query(expected.query)
                        equivalent = [(h.memory_id, h.text, h.score) for h in actual.hits] == [
                            (h.memory_id, h.text, h.score) for h in expected.hits]
                    finally:
                        rebuilt.close()
                    view = store.view()
                    responses = {ObjectRef.parse(view.read_object(ref)['response_ref'])
                                 for _, ref in view.references('model_calls')}
                    sample = dict(review_count=iteration, state_sequence=store.head().sequence,
                        execution_seconds=execution_seconds, incremental=incremental, unchanged=unchanged,
                        audit_seconds=audit_seconds, full_audit_reopen_seconds=reopen_seconds,
                        authoritative_bytes=size(root), index_bytes=size(Path(scratch))-size(root),
                        artifact_bytes=sum(ref.size_bytes for _, ref in view.references('research_artifacts')),
                        raw_response_bytes=sum(ref.size_bytes for ref in responses),
                        evidence_records=len(view.references('evidence')), request_records=len(view.references('model_calls')),
                        rebuilt_query_equal=equivalent, audit_verdict=audit['verdict'])
                    samples.append(sample)
                    print(json.dumps(sample), flush=True)
            finally:
                sources.close()
    return samples


def run(output: Path, counts=(24, 48, 96), research_counts=()):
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
    if research_counts:
        report['research_samples'] = research_workload(output, research_counts)
        report['research_scope'] = ('Fixed source documents and atoms, growing statements, execution-derived evidence and '
            'journaled fake reviewer calls. Full domain audits; fixed input bindings, not Policy or scientific acceptance. '
            'Refresh uses all indexed sources to expose index growth. Units are conservative byte estimates, not tokens.')
        report['source_sha256'].update({path.relative_to(ROOT).as_posix():
            hashlib.sha256(path.read_bytes()).hexdigest() for path in [
                *sorted((ROOT/'src/edara/agent').glob('*.py')), *sorted((ROOT/'tests').glob('*fixture.py')),
                *sorted((ROOT/'tests').glob('test_agent_*.py'))]})
    with open(filesystem_path(output / 'report.json'), 'xb') as handle:
        handle.write(canonical_bytes(report))
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--research-counts', type=int, nargs='+', default=[])
    args = parser.parse_args()
    run(args.output_dir, research_counts=args.research_counts)
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
