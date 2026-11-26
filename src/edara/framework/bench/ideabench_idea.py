"""Read-only Idea-stage candidates for the KDD development comparison.

This adapter does not replace the Plan-only export. It selects exactly one
terminal Idea candidate per case and freezes the native mechanism+prediction
projection used by the external evaluator.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3

from .ideabench import load_case, publish
from .ideabench_run import workspace_for
from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table
from ..policy import tree_store
from ..research.service import ResearchService
from ..storage.readonly import open_readonly_sqlite
from ..topic.service import slug

CANDIDATE_SCHEMA = 'ideabench-idea-candidate/v1'
EXTERNAL_SCHEMA = 'ideabench-external-candidate/v1'
ARMS = ('edara', 'evoscientist', 'ai-scientist-v2')
POLICY = 'terminal-last/v1'
NATIVE_PROJECTION = 'native/mechanism-prediction/v1'


def _clean_text(value):
    return ' '.join(value.split()) if isinstance(value, str) else ''


def native_projection(payload):
    mechanism = _clean_text((payload or {}).get('mechanism'))
    prediction = _clean_text((payload or {}).get('prediction'))
    if not mechanism or not prediction:
        return ''
    return mechanism + ' ' + prediction


def _source_revision(attempt):
    revision = (attempt or {}).get('source_revision') or ((attempt or {}).get('config') or {}).get('source_revision')
    if revision is None:
        return None
    if not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise FrameworkError('benchmark_idea_export_invalid', 'Source revision must be a Git commit')
    return revision


def _profile(attempt, *keys):
    config = (attempt or {}).get('config') or {}
    for key in keys:
        value = config.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _retrieval_receipts(conn, workspace):
    boundary_path = Path(workspace) / 'literature-boundary.json'
    boundary = json.loads(boundary_path.read_text()) if boundary_path.is_file() else None
    query_count = hit_count = 0
    if has_table(conn, 'scout_hits'):
        row = conn.execute('SELECT COUNT(*) FROM scout_hits').fetchone()
        hit_count = int(row[0]) if row else 0
    if has_table(conn, 'scout_sources'):
        row = conn.execute('SELECT COUNT(*) FROM scout_sources').fetchone()
        query_count = int(row[0]) if row else 0
    return {
        'mode': 'native_retrieval',
        'query_count': query_count,
        'hit_count': hit_count,
        'boundary_sha256': digest(boundary) if boundary is not None else None,
        'boundary_protocol': (boundary or {}).get('protocol'),
    }


def _candidate_rows(conn):
    rows = conn.execute(
        "SELECT rowid, version_id, artifact_id, created_at FROM research_versions "
        "WHERE kind='idea' ORDER BY created_at, rowid").fetchall()
    return {row['version_id']: dict(row) for row in rows}


def _find_workspace(case, roots):
    suffix = ('topics', slug(' '.join(case['topic'].split())))
    for root in roots:
        canonical = Path(root) / case['case_id'] / Path(*suffix)
        if canonical.is_dir():
            return canonical
        matches = sorted(Path(root).glob(f'*/{case["case_id"]}/topics/{suffix[1]}/research.db'))
        if matches:
            return matches[0].parent
    return None


def _active_tree_version_ids(conn) -> set[str]:
    if (has_table(conn, 'execution_state')
            and has_table(conn, 'research_tree_branches')
            and has_table(conn, 'research_tree_checkpoints')):
        row = conn.execute(
            'SELECT execution_id, active_branch_id, config_json FROM execution_state '
            'WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1'
        ).fetchone()
        if row:
            round_id = None
            try:
                round_id = json.loads(row['config_json']).get('round_id')
            except (TypeError, ValueError):
                pass
            path = tree_store.active_path(conn, row['execution_id'], row['active_branch_id'], round_id=round_id)
            ids: set[str] = set()
            for branch in path:
                for ckpt in tree_store.list_checkpoints(
                    conn, execution_id=row['execution_id'], branch_id=branch['branch_id'], round_id=round_id
                ):
                    if ckpt.get('version_id'):
                        ids.add(ckpt['version_id'])
            if ids:
                return ids
    if has_table(conn, 'policy_research_tree_states'):
        row = conn.execute('SELECT state_json FROM policy_research_tree_states ORDER BY rowid DESC LIMIT 1').fetchone()
        if row:
            try:
                return set((json.loads(row[0]) or {}).get('active_version_ids') or [])
            except (TypeError, ValueError):
                pass
    return set()


def select_terminal_idea(conn):
    """Select one head without score-based or best-of selection."""
    service = ResearchService(conn)
    snapshot = service.snapshot()
    candidates = [item for item in snapshot.get('candidates', []) if item.get('kind') == 'idea']
    if not candidates:
        return None, None, []
    rows = _candidate_rows(conn)
    by_id = {item['version_id']: item for item in candidates}

    selection = snapshot.get('current_selection') or {}
    selected_id = selection.get('version_id')
    if selected_id in by_id:
        return by_id[selected_id], 'selected', list(by_id)

    active = _active_tree_version_ids(conn)
    active_candidates = [item for item in candidates if item['version_id'] in active]
    if active_candidates:
        active_candidates.sort(key=lambda item: (
            (rows.get(item['version_id']) or {}).get('created_at') or '',
            (rows.get(item['version_id']) or {}).get('rowid') or 0))
        return active_candidates[-1], 'active-path-last', list(by_id)

    candidates.sort(key=lambda item: (
        (rows.get(item['version_id']) or {}).get('created_at') or '',
        (rows.get(item['version_id']) or {}).get('rowid') or 0))
    return candidates[-1], 'authored-last', list(by_id)


def _missing(case, workspace, attempt, reason):
    return {
        'schema_version': CANDIDATE_SCHEMA,
        'case_id': case['case_id'],
        'public_case_sha256': digest(case),
        'setting': case['setting'],
        'split': case['split'],
        'arm': 'edara',
        'candidate_policy': POLICY,
        'projection': NATIVE_PROJECTION,
        'status': 'missing',
        'candidate_source': None,
        'candidate_version_id': None,
        'candidate_text': '',
        'candidate_sha256': None,
        'source_revision': _source_revision(attempt),
        'model_profile': _profile(attempt, 'p2_model_config', 'policy_model_config'),
        'review_profile': _profile(attempt, 'p2_critic_model_config', 'review_model_configs'),
        'qualification': None,
        'idea': None,
        'retrieval_receipts': None,
        'missing_reason': reason,
        'workspace': str(workspace),
        'attempt_sha256': digest(attempt) if attempt is not None else None,
    }


def export_idea_case(case_path, roots, output):
    """Freeze one terminal Idea for a case from the first matching run root."""
    case = load_case(case_path)
    roots = [Path(root).resolve() for root in (roots if isinstance(roots, (list, tuple)) else [roots])]
    workspace = _find_workspace(case, roots)
    if workspace is None:
        # Keep the canonical error/workspace projection while allowing callers to
        # search a mixed-source v6 batch across several roots.
        canonical = workspace_for(case, roots[0] if roots else Path('.'))
        result = _missing(case, canonical, None, 'workspace_missing')
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    attempt_path = workspace.parent.parent / 'attempt.json'
    attempt = json.loads(attempt_path.read_text()) if attempt_path.is_file() else None
    if attempt is not None and attempt.get('case_sha256') != digest(case):
        raise FrameworkError('benchmark_idea_export_invalid', 'Attempt belongs to another public case')
    db_path = workspace / 'research.db'
    if not db_path.is_file():
        result = _missing(case, workspace, attempt, 'research_database_missing')
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    conn = open_readonly_sqlite(db_path)
    try:
        service = ResearchService(conn)
        candidate, source, option_ids = select_terminal_idea(conn)
        if candidate is None:
            result = _missing(case, workspace, attempt, 'idea_missing')
            result['candidate_options'] = option_ids
            publish(Path(output) / (case['case_id'] + '.json'), result)
            return result
        text = native_projection(candidate.get('payload'))
        if not text:
            result = _missing(case, workspace, attempt, 'native_mechanism_or_prediction_missing')
            result.update(candidate_source=source, candidate_version_id=candidate['version_id'],
                          candidate_options=option_ids)
            publish(Path(output) / (case['case_id'] + '.json'), result)
            return result
        qualification = service.eligibility(candidate['version_id'])
        result = {
            'schema_version': CANDIDATE_SCHEMA,
            'case_id': case['case_id'],
            'public_case_sha256': digest(case),
            'setting': case['setting'],
            'split': case['split'],
            'arm': 'edara',
            'candidate_policy': POLICY,
            'projection': NATIVE_PROJECTION,
            'status': 'available',
            'candidate_source': source,
            'candidate_version_id': candidate['version_id'],
            'candidate_artifact_id': candidate['artifact_id'],
            'candidate_content_hash': candidate['content_hash'],
            'candidate_text': text,
            'candidate_sha256': digest(text),
            'source_revision': _source_revision(attempt),
            'model_profile': _profile(attempt, 'p2_model_config', 'policy_model_config'),
            'review_profile': _profile(attempt, 'p2_critic_model_config', 'review_model_configs'),
            'qualification': qualification,
            'idea': candidate['payload'],
            'candidate_options': option_ids,
            'retrieval_receipts': _retrieval_receipts(conn, workspace),
            'missing_reason': None,
            'workspace': str(workspace),
            'attempt_sha256': digest(attempt) if attempt is not None else None,
        }
        publish(Path(output) / (case['case_id'] + '.json'), result)
        return result
    finally:
        conn.close()


def export_idea_batch(batch, roots, output):
    """Export all cases from an existing frozen KDD batch."""
    batch = Path(batch)
    manifest = json.loads((batch / 'manifest.json').read_text())
    if manifest.get('schema_version') != 'edara.ideabench-kdd-batch/v1':
        raise FrameworkError('benchmark_idea_export_invalid', 'An IdeaBench batch manifest is required')
    results = []
    for entry in manifest.get('cases', []):
        case_path = batch / 'public' / (entry['case_id'] + '.json')
        results.append(export_idea_case(case_path, roots, output))
    summary = {
        'schema_version': 'ideabench-idea-export-summary/v1',
        'candidate_policy': POLICY,
        'projection': NATIVE_PROJECTION,
        'planned_denominator': len(results),
        'available': sum(item['status'] == 'available' for item in results),
        'missing': sum(item['status'] == 'missing' for item in results),
        'cases': results,
    }
    publish(Path(output) / 'summary.json', summary)
    return summary


def import_external_candidate(case_path, input_path, output, *, arm='evoscientist'):
    """Validate and freeze one external native-system Idea candidate."""
    case = load_case(case_path)
    if arm not in {'evoscientist', 'ai-scientist-v2'}:
        raise FrameworkError('benchmark_external_candidate_invalid', 'Unknown external Idea arm')
    raw = json.loads(Path(input_path).read_text())
    if not isinstance(raw, dict):
        raise FrameworkError('benchmark_external_candidate_invalid', 'External candidate must be an object')
    status = raw.get('status')
    if status not in {'available', 'missing'}:
        raise FrameworkError('benchmark_external_candidate_invalid', 'External status must be available or missing')
    text = _clean_text(raw.get('candidate_text'))
    revision = raw.get('source_revision')
    if status == 'available' and not text:
        raise FrameworkError('benchmark_external_candidate_invalid', 'Available external candidate needs text')
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{40}', revision)):
        raise FrameworkError('benchmark_external_candidate_invalid', 'External source revision must be a Git commit')
    result = {
        'schema_version': EXTERNAL_SCHEMA,
        'case_id': case['case_id'],
        'public_case_sha256': digest(case),
        'setting': case['setting'],
        'split': case['split'],
        'arm': arm,
        'candidate_policy': 'single-final/v1',
        'projection': raw.get('projection') or 'external-native/v1',
        'status': status,
        'candidate_text': text,
        'candidate_sha256': digest(text) if status == 'available' else None,
        'source_revision': revision,
        'model_profile': raw.get('model_profile') or {},
        'retrieval_receipts': raw.get('retrieval_receipts') or {},
        'native_payload': raw.get('native_payload'),
        'raw_output': raw.get('raw_output'),
        'missing_reason': raw.get('missing_reason'),
        'source_commit': raw.get('source_commit'),
    }
    if result['status'] == 'missing' and not result['missing_reason']:
        raise FrameworkError('benchmark_external_candidate_invalid', 'Missing external candidate needs a reason')
    if result['raw_output'] is not None and result.get('raw_output_sha256') is None:
        result['raw_output_sha256'] = digest(result['raw_output'])
    publish(Path(output) / (case['case_id'] + '.json'), result)
    return result


def validate_candidate(candidate, *, case_id, public_sha256, arm):
    schema = (
        EXTERNAL_SCHEMA
        if arm in {'evoscientist', 'ai-scientist-v2'}
        else CANDIDATE_SCHEMA
    )
    if (candidate.get('schema_version') != schema or candidate.get('arm') != arm
            or candidate.get('case_id') != case_id
            or candidate.get('public_case_sha256') != public_sha256
            or candidate.get('status') not in {'available', 'missing'}):
        raise FrameworkError('benchmark_idea_candidate_invalid', 'Idea candidate binding differs')
    text = candidate.get('candidate_text')
    if candidate['status'] == 'available':
        if (not isinstance(text, str) or not text.strip()
                or candidate.get('candidate_sha256') != digest(text)):
            raise FrameworkError('benchmark_idea_candidate_invalid', 'Available Idea candidate is not frozen')
    elif text not in {'', None} or candidate.get('candidate_sha256') is not None:
        raise FrameworkError('benchmark_idea_candidate_invalid', 'Missing candidate cannot carry text')
    return candidate
