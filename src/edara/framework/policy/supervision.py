"""Run liveness checks over native records, separate from scientific judgment."""
from .program_schedule import next_program_obligation

PROTOCOL = 'bounded-design/v1'


def progress_binding(view):
    """Observable obligations, not author wording, version numbers or atom count."""
    artifacts = view.get('research', {}).get('artifacts', [])
    return {
        'stages': sorted({v['kind'] for v in artifacts}),
        'reviewed': sorted({(v['kind'], v.get('lineage_id', v.get('artifact_id', v['kind'])))
            for v in artifacts if v.get('eligibility', {}).get('review_completed')}),
        'resolved': sorted(p['problem_id'] for p in view.get('problems', []) if p.get('status') == 'resolved'),
        'reachable': sorted(a['action'] for a in view.get('allowed', []) if a.get('enabled')
            and a['action'] in {'author_artifact', 'review_version', 'compare_candidates',
                                'select_candidate', 'conclude'}),
    }


def stagnation(records, view):
    """Bound unverified execution work even in light mode without audit calls."""
    binding = progress_binding(view)
    evidence_streak = 0
    repeated = []
    reading_segment = True
    for record in reversed(records):
        before = record['observation']
        if progress_binding(before) != binding:
            break
        action = record['action']
        if action == 'inspect' and reading_segment:
            from ..research.store import digest
            decision = record['decision']
            parameters = decision.get('parameters') or {}
            repeated.append(digest([decision.get('target'), parameters.get('identity'),
                parameters.get('collection'), parameters.get('cursor'), parameters.get('limit'),
                {key: value for key, value in record['result'].items() if key != 'outcome'}]))
        elif action != 'inspect':
            reading_segment = False
        if action in {'seek_evidence', 'admit_evidence', 'assess_evidence'} and record['result'].get('status') not in {
                'not_executed', 'source_unavailable', 'unavailable', 'waiting', 'failed', 'paused'}:
            evidence_streak += 1
    from collections import Counter
    if any(count >= 3 for count in Counter(repeated).values()):
        return {'code': 'repeated_inspection', 'count': 3, 'scientific_acceptance': False}
    if evidence_streak >= 3:
        return {'code': 'evidence_progress_unconfirmed', 'count': evidence_streak,
                'scientific_acceptance': False}
    return None


def execution_failure(conn, view):
    failure = mandatory_failure(view)
    if failure or not enabled(view):
        return failure
    from ..execution.store import rows, has_table
    import json
    if not has_table(conn, 'policy_steps'):
        return None
    records = []
    for step in rows(conn, "SELECT action,observation_json,decision_json,result_json FROM policy_steps "
                          "WHERE status IN ('done','done_recovered') ORDER BY rowid"):
        observation = json.loads(step['observation_json'] or '{}')
        if observation.get('topic_core', {}).get('round_id') != view.get('topic_core', {}).get('round_id'):
            continue
        records.append({'action': step['action'], 'observation': observation,
            'decision': json.loads(step['decision_json'] or '{}'), 'result': json.loads(step['result_json'] or '{}')})
    return stagnation(records, view)


def enabled(view):
    return (view.get('mandate', {}).get('idea_portfolio') or {}).get('supervision_protocol') == PROTOCOL


def mandatory_failure(view):
    """Material acquisition cannot repair an isolated required Review contract."""
    if not enabled(view):
        return None
    obligation = next_program_obligation(view)
    if obligation and 'allowed' in view and not any(a['action'] == obligation['action'] for a in view['allowed']):
        return {'code': 'mandatory_action_missing', 'task': obligation, 'scientific_acceptance': False}
    active = set((view.get('research_tree') or {}).get('active_version_ids', []))
    for failure in view.get('task_failures', []):
        task = failure['task']
        if failure.get('category') not in {'engineering', 'output_contract', 'authorization', 'integrity'}:
            continue
        if failure.get('next_action') not in {'isolate_and_replan', 'pause_for_reconciliation', 'request_configuration'}:
            continue
        targets = set(task['targets'])
        required = (obligation and task['action'] == obligation['action']
                    and (not obligation.get('target') or obligation['target'] in targets))
        required = required or (task['action'] in {'review_version', 'author_artifact'} and bool(targets & active))
        if required:
            return {'code': 'mandatory_action_unavailable', 'failure_id': failure['failure_id'],
                    'task': task, 'scientific_acceptance': False}
    return None


def pause_for_diagnosis(loop, reason, diagnostics=None):
    if (loop.config.get('idea_portfolio') or {}).get('supervision_protocol') != PROTOCOL:
        return
    from ..execution.store import digest
    from ..execution.service import RuntimeControlError
    execution = loop.runtime.get_execution(loop.execution_id)
    loop.runtime.control(loop.execution_id, 'pause', expected_control_revision=execution['control_revision'],
        idempotency_key='supervision-pause:' + digest([loop.execution_id, execution['control_revision'], str(reason)]),
        reason=str(reason))
    raise RuntimeControlError('runtime_paused', str(reason),
        diagnostics={'supervision_protocol': PROTOCOL, 'reason': str(reason),
                     **(diagnostics or {}), 'scientific_acceptance': False})
