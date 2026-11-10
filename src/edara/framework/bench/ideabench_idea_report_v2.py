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


def _edara_cohorts(edara_by_id, other_by_id, ordered):
    groups = defaultdict(list)
    for identity in ordered:
        row = edara_by_id[identity]
        groups[row.get('source_revision') or 'unbound'].append(identity)
    result = {}
    for source, identities in sorted(groups.items()):
        result[source] = {
            'case_ids': identities,
            'paired': _pair(edara_by_id, other_by_id, identities),
        }
    return result


def build_three_arm_idea_report(
    *,
    edara_bundle,
    edara_judge,
    edara_semantic,
    evoscientist_bundle=None,
    evoscientist_judge=None,
    evoscientist_semantic=None,
    ai_scientist_v2_bundle=None,
    ai_scientist_v2_judge=None,
    ai_scientist_v2_semantic=None,
    output,
):
    edara_bundle, edara_rows = _case_rows(edara_bundle, edara_judge, edara_semantic)
    ordered = [case['case_id'] for case in edara_bundle['cases']]
    evo_values = (
        evoscientist_bundle,
        evoscientist_judge,
        evoscientist_semantic,
    )
    ai_values = (
        ai_scientist_v2_bundle,
        ai_scientist_v2_judge,
        ai_scientist_v2_semantic,
    )
    if any(value is not None for value in evo_values) and not all(
        value is not None for value in evo_values
    ):
        raise FrameworkError(
            'benchmark_idea_report_invalid',
            'EvoScientist bundle, judge, and semantic inputs must be provided together',
        )
    if any(value is not None for value in ai_values) and not all(
        value is not None for value in ai_values
    ):
        raise FrameworkError(
            'benchmark_idea_report_invalid',
            'AI-Scientist-v2 bundle, judge, and semantic inputs must be provided together',
        )
    if all(value is None for value in evo_values + ai_values):
        raise FrameworkError(
            'benchmark_idea_report_invalid',
            'At least one external comparison arm is required',
        )

    external = {}
    if all(value is not None for value in evo_values):
        evo_bundle, evo_rows = _case_rows(
            evoscientist_bundle, evoscientist_judge, evoscientist_semantic)
        external['evoscientist'] = (evo_bundle, evo_rows)
    if all(value is not None for value in ai_values):
        ai_bundle, ai_rows = _case_rows(
            ai_scientist_v2_bundle,
            ai_scientist_v2_judge,
            ai_scientist_v2_semantic,
        )
        external['ai-scientist-v2'] = (ai_bundle, ai_rows)
    for arm, (bundle, _) in external.items():
        if [case['case_id'] for case in bundle['cases']] != ordered:
            raise FrameworkError(
                'benchmark_idea_report_invalid',
                f'{arm} must retain the same ordered topic cohort',
            )

    rows_by_arm = {
        'edara': edara_rows,
        **{arm: rows for arm, (_, rows) in external.items()},
    }
    by_id = {
        arm: _by_case(rows)
        for arm, rows in rows_by_arm.items()
    }
    arms_report = {}
    for arm in ('edara', 'evoscientist', 'ai-scientist-v2'):
        if arm not in rows_by_arm:
            continue
        bundle = (
            edara_bundle
            if arm == 'edara'
            else external[arm][0]
        )
        rows = rows_by_arm[arm]
        arms_report[arm] = {
            'bundle_sha256': digest(bundle),
            'attempted': len(ordered),
            'available': sum(row['status'] == 'available' for row in rows),
            'missing': sum(row['status'] == 'missing' for row in rows),
            'retrieval_modes': _retrieval_modes(rows),
        }

    pairings = {}
    ordered_external = [
        arm for arm in ('evoscientist', 'ai-scientist-v2')
        if arm in by_id
    ]
    for arm in ordered_external:
        cohorts = _edara_cohorts(
            by_id['edara'], by_id[arm], ordered)
        pairings[f'edara-{arm}'] = {
            'overall_metrics_suppressed': True,
            'reason': 'E-DARA source revisions are mixed and must not be pooled',
            'source_cohorts': {
                source: values['paired']
                for source, values in cohorts.items()
            },
        }
    if {'evoscientist', 'ai-scientist-v2'} <= set(by_id):
        pairings['evoscientist-ai-scientist-v2'] = _pair(
            by_id['evoscientist'], by_id['ai-scientist-v2'], ordered)

    cases = []
    for identity in ordered:
        row = {'case_id': identity}
        for arm in ('edara', 'evoscientist', 'ai-scientist-v2'):
            if arm in by_id:
                row[arm] = by_id[arm][identity]
        cases.append(row)

    report = {
        'schema_version': 'ideabench-idea-comparison-report/v2',
        'revision': edara_bundle['revision'],
        'candidate_level': 'idea',
        'planned_denominator': len(ordered),
        'arms_included': [
            arm for arm in ('edara', 'evoscientist', 'ai-scientist-v2')
            if arm in arms_report
        ],
        'judge': 'GLM-5.3-flash provisional substitute; official KDD judge is GPT-4o',
        'arms': arms_report,
        'pairings': pairings,
        'cases': cases,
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
