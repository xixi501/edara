"""Paired report for the frozen Idea-level KDD comparison."""
from __future__ import annotations

import json
from pathlib import Path
import statistics

from .ideabench import publish
from .ideabench_eval import load_bundle
from ..domain.contracts import FrameworkError
from ..execution.store import digest

METRICS = ('idea_overlap', 'novelty', 'feasibility', 'bert_score_f1', 'rouge1', 'rougeL', 'bleu')


def _load_json(path):
    return json.loads(Path(path).read_text())


def _case_rows(bundle, judge_root, semantic_root):
    bundle = load_bundle(bundle)
    semantic = _load_json(Path(semantic_root) / 'semantic-results.json')
    semantic_cases = {item['case_id']: item for item in semantic.get('cases', [])}
    rows = []
    for case in bundle['cases']:
        judge_path = Path(judge_root) / case['case_id'] / 'result.json'
        judged = _load_json(judge_path) if judge_path.is_file() else {}
        scores = judged.get('scores') or {}
        sem = semantic_cases.get(case['case_id']) or {}

        def judge_score(metric):
            item = scores.get(metric) or {}
            return item.get('score') if item.get('status') == 'valid' else None

        def semantic_score(metric):
            if sem.get('status') != 'valid':
                return None
            if metric == 'bert_score_f1':
                return (sem.get('bert_score') or {}).get('f1')
            if metric in {'rouge1', 'rougeL'}:
                return (sem.get('rouge_score') or {}).get(metric)
            return (sem.get('bleu_score') or {}).get('bleu')

        values = {
            'idea_overlap': judge_score('idea_overlap'),
            'novelty': judge_score('novelty'),
            'feasibility': judge_score('feasibility'),
            'bert_score_f1': semantic_score('bert_score_f1'),
            'rouge1': semantic_score('rouge1'),
            'rougeL': semantic_score('rougeL'),
            'bleu': semantic_score('bleu'),
        }
        rows.append({
            'case_id': case['case_id'],
            'status': case['status'],
            'source_revision': case.get('source_revision'),
            'candidate_sha256': case.get('candidate_text_sha256'),
            'word_count': case.get('word_count'),
            'judge_status': judged.get('status'),
            'semantic_status': sem.get('status'),
            'model_profile': case.get('model_profile') or {},
            'retrieval_receipts': case.get('retrieval_receipts') or {},
            'scores': values,
        })
    return bundle, rows


def _retrieval_modes(rows):
    return sorted({str((row.get('retrieval_receipts') or {}).get('mode') or 'unknown')
                   for row in rows})


def _paired_summary(left, right):
    summary = {}
    for metric in METRICS:
        pairs = [(a['scores'].get(metric), b['scores'].get(metric))
                 for a, b in zip(left, right)
                 if isinstance(a['scores'].get(metric), (int, float))
                 and isinstance(b['scores'].get(metric), (int, float))]
        if pairs:
            diffs = [a - b for a, b in pairs]
            summary[metric] = {
                'n': len(pairs),
                'left_mean': statistics.mean(a for a, _ in pairs),
                'right_mean': statistics.mean(b for _, b in pairs),
                'mean_difference': statistics.mean(diffs),
                'median_difference': statistics.median(diffs),
                'left_wins': sum(a > b for a, b in pairs),
                'ties': sum(a == b for a, b in pairs),
                'right_wins': sum(a < b for a, b in pairs),
            }
        else:
            summary[metric] = {
                'n': 0, 'left_mean': None, 'right_mean': None,
                'mean_difference': None, 'median_difference': None,
                'left_wins': 0, 'ties': 0, 'right_wins': 0,
            }
    return summary


def build_idea_report(*, edara_bundle, edara_judge, edara_semantic,
                      evoscientist_bundle, evoscientist_judge, evoscientist_semantic,
                      output):
    edara_bundle, edara_rows = _case_rows(edara_bundle, edara_judge, edara_semantic)
    evo_bundle, evo_rows = _case_rows(evoscientist_bundle, evoscientist_judge, evoscientist_semantic)
    edara_by_id = {row['case_id']: row for row in edara_rows}
    evo_by_id = {row['case_id']: row for row in evo_rows}
    if set(edara_by_id) != set(evo_by_id):
        raise FrameworkError('benchmark_idea_report_invalid', 'Arms have different topic cohorts')
    ordered = [case['case_id'] for case in edara_bundle['cases']]
    edara_rows = [edara_by_id[identity] for identity in ordered]
    evo_rows = [evo_by_id[identity] for identity in ordered]
    paired = [
        {'case_id': identity, 'edara': edara_by_id[identity], 'evoscientist': evo_by_id[identity]}
        for identity in ordered
    ]
    report = {
        'schema_version': 'ideabench-idea-comparison-report/v1',
        'revision': edara_bundle['revision'],
        'candidate_level': 'idea',
        'planned_denominator': len(ordered),
        'judge': 'GLM-5.3-flash provisional substitute; official KDD judge is GPT-4o',
        'arms': {
            'edara': {
                'bundle_sha256': digest(edara_bundle),
                'attempted': len(ordered),
                'available': sum(row['status'] == 'available' for row in edara_rows),
                'missing': sum(row['status'] == 'missing' for row in edara_rows),
            },
            'evoscientist': {
                'bundle_sha256': digest(evo_bundle),
                'attempted': len(ordered),
                'available': sum(row['status'] == 'available' for row in evo_rows),
                'missing': sum(row['status'] == 'missing' for row in evo_rows),
            },
        },
        'paired_denominator': sum(
            a['status'] == 'available' and b['status'] == 'available'
            for a, b in zip(edara_rows, evo_rows)),
        'metrics': _paired_summary(edara_rows, evo_rows),
        'retrieval_modes': {
            'edara': _retrieval_modes(edara_rows),
            'evoscientist': _retrieval_modes(evo_rows),
        },
        'cases': paired,
        'limitations': ([
            'P0 reuses the mixed-source v6 E-DARA outputs; this is an engineering pilot.',
            'The EvoScientist arm used the main agent with an idea-only output contract, not the '
            'full native research-ideation skill or paper-navigator workflow.',
            'The E-DARA arm reused native v6 retrieval while EvoScientist consumed a shared Scout '
            'packet; both used the same boundary, but the retrieval paths are not identical.',
            'The external judge is GLM-5.3-flash, not the official GPT-4o judge.',
            'One frozen candidate per topic; no best-of or multiple-candidate selection.',
            'No component ablation is performed.'
        ] if 'shared_scout_retrieval' in _retrieval_modes(evo_rows) else [
            'P0 reuses the mixed-source v6 E-DARA outputs; this is an engineering pilot.',
            'EvoScientist was run idea-only with no tools over the same three supplied abstracts; '
            'it is not a retrieval-matched arm against the E-DARA v6 native-retrieval outputs.',
            'The EvoScientist arm used the main agent with an idea-only output contract, not the '
            'full native research-ideation skill or paper-navigator workflow.',
            'The external judge is GLM-5.3-flash, not the official GPT-4o judge.',
            'One frozen candidate per topic; no best-of or multiple-candidate selection.',
            'No component ablation is performed.'
        ]),
    }
    publish(Path(output) / 'report.json', report)
    return report
