"""Read-only mature-hypothesis projections from existing E-DARA Idea runs."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from .ideabench import load_case, publish
from .ideabench_idea import (
    CANDIDATE_SCHEMA,
    _find_workspace,
    _missing,
    _profile,
    _retrieval_receipts,
    _source_revision,
)
from ..domain.contracts import FrameworkError
from ..execution.store import digest
from ..policy import research_tree
from ..research.service import ResearchService

STAGES = ('proposal', 'plan')


def _clean(value):
    return ' '.join(value.split()) if isinstance(value, str) else ''


def _stage_rows(conn, kind):
    return [
        dict(row)
        for row in conn.execute(
            "SELECT rowid,version_id,artifact_id,created_at FROM research_versions "
            "WHERE kind=? ORDER BY created_at,rowid",
            (kind,),
        )
    ]


def _active_heads(conn, kind):
    rows = _stage_rows(conn, kind)
    if not rows:
        return []
    state = research_tree.view(conn) if research_tree.enabled(conn) else {}
    active = set(state.get('active_version_ids', []))
    selected = [row for row in rows if row['version_id'] in active]
    return selected or rows


def _stage_head(conn, stage):
    kind = 'experiment_plan' if stage == 'plan' else 'proposal'
    rows = _active_heads(conn, kind)
    return rows[-1] if rows else None


def _parent_idea(service, version):
    pending = [dependency['version_id'] for dependency in version['dependencies']]
    seen = set()
    ideas = []
    while pending:
        identity = pending.pop(0)
        if identity in seen:
            continue
        seen.add(identity)
        current = service.get_version(identity)
        if current is None:
            continue
        if current['kind'] == 'idea':
            ideas.append(current)
        pending.extend(
            dependency['version_id'] for dependency in current['dependencies'])
    return ideas[-1] if ideas else None


def _projection(stage, version, service):
    if stage == 'plan':
        text = _clean(version['payload'].get('hypothesis'))
        return {
            'text': text,
            'projection': 'mature/plan-hypothesis/v1',
            'parts': {'hypothesis': text},
            'parent_idea_version_id': None,
        }
    idea_text = _clean(version['payload'].get('idea'))
    parent = _parent_idea(service, version)
    prediction = _clean((parent or {}).get('payload', {}).get('prediction'))
    text = ' '.join(part for part in (idea_text, prediction) if part)
    return {
        'text': text,
        'projection': 'mature/proposal-idea-plus-parent-prediction/v1',
        'parts': {'proposal_idea': idea_text, 'parent_idea_prediction': prediction},
        'parent_idea_version_id': (parent or {}).get('version_id'),
    }


def _profile_for(attempt, stage):
    keys = (
        ('experiment_plan_model_config', 'p3_editor_model_config', 'policy_model_config')
        if stage == 'plan'
        else ('proposal_model_config', 'p3_editor_model_config', 'policy_model_config')
    )
    return _profile(attempt, *keys)


def export_maturity_case(case_path, roots, output, *, stage):
    if stage not in STAGES:
        raise FrameworkError('benchmark_maturity_export_invalid', 'Unknown maturity stage')
    case = load_case(case_path)
    roots = [Path(root).resolve() for root in (
        roots if isinstance(roots, (list, tuple)) else [roots])]
    workspace = _find_workspace(case, roots)
    if workspace is None:
        from .ideabench_run import workspace_for
        canonical = workspace_for(case, roots[0] if roots else Path('.'))
        result = _missing(case, canonical, None, 'workspace_missing')
        result.update(
            projection=f'mature/{stage}/v1',
            source_stage=stage,
            source_version_id=None,
        )
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    attempt_path = workspace.parent.parent / 'attempt.json'
    attempt = json.loads(attempt_path.read_text()) if attempt_path.is_file() else None
    if attempt is not None and attempt.get('case_sha256') != digest(case):
        raise FrameworkError(
            'benchmark_maturity_export_invalid',
            'Attempt belongs to another public case',
        )
    db_path = workspace / 'research.db'
    if not db_path.is_file():
        result = _missing(case, workspace, attempt, 'research_database_missing')
        result.update(
            projection=f'mature/{stage}/v1',
            source_stage=stage,
            source_version_id=None,
        )
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    conn = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    try:
        selected = _stage_head(conn, stage)
        if selected is None:
            result = _missing(case, workspace, attempt, f'{stage}_missing')
            result.update(
                projection=f'mature/{stage}/v1',
                source_stage=stage,
                source_version_id=None,
            )
            publish(Path(output) / (case['case_id'] + '.json'), result)
            return result
        service = ResearchService(conn)
        version = service.get_version(selected['version_id'])
        projected = _projection(stage, version, service)
        if not projected['text']:
            result = _missing(
                case, workspace, attempt, f'{stage}_projection_fields_missing')
            result.update(
                projection=projected['projection'],
                source_stage=stage,
                source_version_id=version['version_id'],
            )
            publish(Path(output) / (case['case_id'] + '.json'), result)
            return result
        qualification = service.eligibility(version['version_id'])
        result = {
            'schema_version': CANDIDATE_SCHEMA,
            'case_id': case['case_id'],
            'public_case_sha256': digest(case),
            'setting': case['setting'],
            'split': case['split'],
            'arm': 'edara',
            'candidate_policy': 'maturity-active-path-last/v1',
            'projection': projected['projection'],
            'status': 'available',
            'candidate_source': 'active-path-last',
            'candidate_version_id': version['version_id'],
            'candidate_artifact_id': version['artifact_id'],
            'candidate_content_hash': version['content_hash'],
            'candidate_text': projected['text'],
            'candidate_sha256': digest(projected['text']),
            'source_revision': _source_revision(attempt),
            'model_profile': _profile_for(attempt, stage),
            'review_profile': _profile(
                attempt, 'p2_critic_model_config', 'review_model_configs'),
            'qualification': qualification,
            'idea': version['payload'],
            'source_stage': stage,
            'source_version_id': version['version_id'],
            'source_projection_parts': projected['parts'],
            'parent_idea_version_id': projected['parent_idea_version_id'],
            'retrieval_receipts': _retrieval_receipts(conn, workspace),
            'missing_reason': None,
            'workspace': str(workspace),
            'attempt_sha256': digest(attempt) if attempt is not None else None,
        }
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    finally:
        conn.close()


def export_maturity_batch(batch, roots, output, *, stage):
    batch = Path(batch)
    manifest = json.loads((batch / 'manifest.json').read_text())
    if manifest.get('schema_version') != 'edara.ideabench-kdd-batch/v1':
        raise FrameworkError(
            'benchmark_maturity_export_invalid',
            'An IdeaBench batch manifest is required',
        )
    results = [
        export_maturity_case(
            batch / 'public' / (entry['case_id'] + '.json'),
            roots,
            output,
            stage=stage,
        )
        for entry in manifest.get('cases', [])
    ]
    summary = {
        'schema_version': 'ideabench-maturity-export-summary/v1',
        'source_stage': stage,
        'planned_denominator': len(results),
        'available': sum(item['status'] == 'available' for item in results),
        'missing': sum(item['status'] == 'missing' for item in results),
        'cases': results,
    }
    publish(Path(output) / 'summary.json', summary)
    return summary
