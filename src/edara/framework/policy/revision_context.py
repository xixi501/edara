"""Bounded facts connecting author intent, exact changes and independent feedback."""
from __future__ import annotations

import json

from ..execution.store import has_table
from ..research.review_changes import changed_paths
from ..research.service import ResearchService
from ..domain.review_packet import _filter_artifact
from . import research_rounds

PROTOCOL = 'revision-context/v1'


def _scoped_step(conn, step: dict) -> bool:
    rid = research_rounds.active_id(conn)
    if rid is None:
        return True
    if has_table(conn, 'policy_runs'):
        r = conn.execute('SELECT execution_id FROM policy_runs WHERE policy_run_id=?', (step.get('policy_run_id'),)).fetchone()
        if r and r[0]:
            return research_rounds.execution_round(conn, r[0]) == research_rounds.scope_id(conn)
    return True


def build(conn, artifacts, problems, *, contract=None, before_step_rowid=None):
    service = ResearchService(conn)
    contract = contract or service.current_contract()
    result = {'protocol': PROTOCOL, 'attempts': [], 'complete_history': False,
              'interpretation': 'Exact recorded intentions, textual changes and Review states; not a scientific progress verdict.'}
    if not contract or not has_table(conn, 'policy_steps'):
        return result
    scope = set(contract['payload']['scope_rq_ids'])
    # Focus on currently relevant artifacts. Original histories remain inspectable.
    for head in artifacts:
        related = [p for p in problems if p.get('stage') == head['kind'] and any(
            f.get('target_version') == head['version_id'] for f in p.get('feedback', []))]
        if not related:
            continue
        version = service.get_version(head['version_id'])
        for _ in range(3):
            if not version or version['topic_contract_version'] != contract['version_id']:
                break
            previous = service.get_version(version['parent_version_id']) if version.get('parent_version_id') else None
            if not previous or previous['topic_contract_version'] != contract['version_id']:
                break
            records = conn.execute("SELECT step_id,policy_run_id,decision_json FROM policy_steps "
                "WHERE action='author_artifact' AND status IN ('done','done_recovered') "
                "AND json_extract(result_json,'$.version_id')=? AND (? IS NULL OR rowid<?) ORDER BY rowid DESC",
                (version['version_id'], before_step_rowid, before_step_rowid))
            step = next((dict(r) for r in records if _scoped_step(conn, dict(r))), None)
            decision = json.loads(step['decision_json']) if step else {}
            paths = changed_paths(_filter_artifact(previous['payload'], scope), _filter_artifact(version['payload'], scope))
            feedback = [dict(f) for p in related for f in p.get('feedback', [])
                        if f.get('source_version') == version['version_id']]
            result['attempts'].append({'head_version_id': head['version_id'], 'version_id': version['version_id'],
                'base_version_id': previous['version_id'], 'kind': version['kind'],
                'problem_ids': [p['problem_id'] for p in related],
                'step_id': step['step_id'] if step else None,
                'intent': {k: decision[k] for k in ('reason', 'proposed_change', 'expected_information_or_resolution') if k in decision},
                'changed_paths': paths[:12], 'omitted_changed_paths': max(0, len(paths)-12),
                'subsequent_review': feedback, 'review_state': 'recorded' if feedback else 'inspect_exact_version',
                'detail_refs': [{'action': 'inspect', 'target': version['version_id']},
                                {'action': 'inspect', 'target': previous['version_id']}]})
            if len(result['attempts']) == 3:
                return result
            version = previous
    return result
