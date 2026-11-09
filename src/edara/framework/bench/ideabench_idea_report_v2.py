"""Three-arm Idea-level report with source-cohort-safe E-DARA comparisons."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .ideabench import publish
from .ideabench_idea_report import _case_rows, _paired_summary, _retrieval_modes
from .ideabench_eval import load_bundle
from ..domain.contracts import FrameworkError
from ..execution.store import digest


def _by_case(rows):
    return {row['case_id']: row for row in rows}


def _pair(left_by_id, right_by_id, ordered):
    left = [left_by_id[identity] for identity in ordered]
    right = [right_by_id[identity] for identity in ordered]
    paired = sum(
        a['status'] == 'available' and b['status'] == 'available'
        for a, b in zip(left, right)
    )
    return {
        'paired_denominator': paired,
        'metrics': _paired_summary(left, right),
        'cases': [
            {'case_id': identity, 'left': a, 'right': b}
            for identity, a, b in zip(ordered, left, right)
        ],
    }


def _edara_cohorts(edara_by_id, evo_by_id, ai_by_id, ordered):
    groups = defaultdict(list)
    for identity in ordered:
        row = edara_by_id[identity]
        groups[row.get('source_revision') or 'unbound'].append(identity)
    result = {}
    for source, identities in sorted(groups.items()):
        result[source] = {
            'case_ids': identities,
            'evoscientist': _pair(edara_by_id, evo_by_id, identities),
            'ai-scientist-v2': _pair(edara_by_id, ai_by_id, identities),
        }
    return result


def build_three_arm_idea_report(
    *,
    edara_bundle,
    edara_judge,
    edara_semantic,
    evoscientist_bundle,
    evoscientist_judge,
    evoscientist_semantic,
    ai_scientist_v2_bundle,
    ai_scientist_v2_judge,
    ai_scientist_v2_semantic,
    output,
):
    edara_bundle, edara_rows = _case_rows(edara_bundle, edara_judge, edara_semantic)
    evo_bundle, evo_rows = _case_rows(
        evoscientist_bundle, evoscientist_judge, evoscientist_semantic)
    ai_bundle, ai_rows = _case_rows(
        ai_scientist_v2_bundle, ai_scientist_v2_judge, ai_scientist_v2_semantic)
    ordered = [case['case_id'] for case in edara_bundle['cases']]
    evo_order = [case['case_id'] for case in evo_bundle['cases']]
    ai_order = [case['case_id'] for case in ai_bundle['cases']]
    if evo_order != ordered or ai_order != ordered:
        raise FrameworkError(
            'benchmark_idea_report_invalid',
            'All three arms must retain the same ordered topic cohort',
        )
    edara_by_id, evo_by_id, ai_by_id = map(_by_case, (edara_rows, evo_rows, ai_rows))
    cohorts = _edara_cohorts(
        edara_by_id, evo_by_id, ai_by_id, ordered)
    report = {
        'schema_version': 'ideabench-idea-comparison-report/v2',
        'revision': edara_bundle['revision'],
        'candidate_level': 'idea',
        'planned_denominator': len(ordered),
        'judge': 'GLM-5.3-flash provisional substitute; official KDD judge is GPT-4o',
        'arms': {
            arm: {
                'bundle_sha256': digest(bundle),
                'attempted': len(ordered),
                'available': sum(row['status'] == 'available' for row in rows),
                'missing': sum(row['status'] == 'missing' for row in rows),
                'retrieval_modes': _retrieval_modes(rows),
            }
            for arm, bundle, rows in (
                ('edara', edara_bundle, edara_rows),
                ('evoscientist', evo_bundle, evo_rows),
                ('ai-scientist-v2', ai_bundle, ai_rows),
            )
        },
        'pairings': {
            'edara-evoscientist': {
                'overall_metrics_suppressed': True,
                'reason': 'E-DARA source revisions are mixed and must not be pooled',
                'source_cohorts': {
                    source: values['evoscientist']
                    for source, values in cohorts.items()
                },
            },
            'edara-ai-scientist-v2': {
                'overall_metrics_suppressed': True,
                'reason': 'E-DARA source revisions are mixed and must not be pooled',
                'source_cohorts': {
                    source: values['ai-scientist-v2']
                    for source, values in cohorts.items()
                },
            },
            'evoscientist-ai-scientist-v2': _pair(evo_by_id, ai_by_id, ordered),
        },
        'cases': [
            {
                'case_id': identity,
                'edara': edara_by_id[identity],
                'evoscientist': evo_by_id[identity],
                'ai-scientist-v2': ai_by_id[identity],
            }
            for identity in ordered
        ],
        'limitations': [
            'E-DARA Idea candidates come from mixed historical source revisions.',
            'Formal E-DARA means are reported only inside exact source cohorts.',
            'The external arms use native autonomous retrieval, while E-DARA retains its historical native retrieval.',
            'The external judge is GLM-5.3-flash, not the official GPT-4o judge.',
            'One terminal candidate per arm and topic; no external best-of selection.',
        ],
    }
    publish(Path(output) / 'report.json', report)
    return report
