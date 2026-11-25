"""Run liveness checks over native records, separate from scientific judgment."""
from .program_schedule import next_program_obligation

PROTOCOL = 'bounded-design/v1'
OBLIGATION_PROTOCOL = 'bounded-design/v2'
PROTOCOLS = (PROTOCOL, OBLIGATION_PROTOCOL)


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
    if (view.get('mandate', {}).get('idea_portfolio') or {}).get('supervision_protocol') == OBLIGATION_PROTOCOL:
        return evidence_stagnation(records, view)
    if evidence_streak >= 3:
        return {'code': 'evidence_progress_unconfirmed', 'count': evidence_streak,
                'scientific_acceptance': False}
    return None


def evidence_stagnation(records, view):
    """Count closed evidence work against its stable obligation, across restarts."""
    from collections import Counter
    from ..research.store import digest

    cycles, unsuccessful, repeated = {}, Counter(), Counter()
    current = progress_binding(view)
    for index, record in enumerate(records):
        before = progress_binding(record['observation'])
        next_view = records[index + 1]['observation'] if index + 1 < len(records) else view
        after = progress_binding(next_view)
        resolved = set(before['resolved'])
        for key in resolved:
            cycles.pop(key, None)
            unsuccessful.pop(key, None)
        action, decision, result = record['action'], record['decision'], record['result']
        params = decision.get('parameters') or {}
        keys = set(decision.get('problem_ids') or ())
        if params.get('novelty_lineage_id'):
            keys.add('novelty:' + params['novelty_lineage_id'])
        keys.update(m['evidence_target']['need_id'] for m in params.get('members', [])
                    if (m.get('evidence_target') or {}).get('need_id'))
        target = params.get('evidence_target') or {}
        if target.get('need_id'):
            keys.add(target['need_id'])
        status = result.get('status')
        if action in {'author_artifact', 'review_version', 'compare_candidates'}:
            # A new draft can change the answer to an open problem. Wait for
            # its Review. Handoffs and unchanged drafts have no new Review.
            if action == 'author_artifact':
                if status != 'needs_policy' and not (
                        status == 'done' and result.get('author_result') == 'unchanged'):
                    continue
            elif status != 'done':
                continue
            identity = decision.get('target_version')
            observation = record['observation']
            versions = observation.get('research', {}).get('artifacts', [])
            refs = set(decision.get('evidence_refs') or ())
            if action == 'review_version':
                recovered = (result.get('outcome') or {}).get('recovery_completion')
                if (not identity or result.get('version_id') != identity
                        or not (result.get('eligibility') or {}).get('review_completed')
                        or (result.get('reused') and not recovered)):
                    continue
                version = next((v for v in versions if v['version_id'] == identity), None)
                if version is None:
                    continue
                # Review task problem_refs are optional. Use the saved revision
                # and feedback for the exact reviewed head.
                keys.update(version.get('provenance', {}).get('finding_ids', []))
                keys.update(p['problem_id'] for p in observation.get('problems', [])
                            if any(f.get('target_version') == identity for f in p.get('feedback', [])))
                refs = {e['evidence_id'] for e in version.get('evidence', [])}
            if action == 'compare_candidates':
                keys.update('novelty:' + v['lineage_id'] for v in versions
                            if v.get('version_id') in decision.get('parent_versions', []) and v.get('lineage_id'))
            for key in keys & cycles.keys():
                cycle = cycles[key]
                if refs & cycle['evidence'] or action == 'compare_candidates':
                    cycles.pop(key)
                    if set(after['stages']) - set(before['stages']) or key in after['resolved']:
                        unsuccessful.pop(key, None)
                    else:
                        unsuccessful[key] += 1
            continue
        if action not in {'seek_evidence', 'admit_evidence', 'assess_evidence'} or status in {
                'not_executed', 'source_unavailable', 'waiting', 'failed', 'paused', 'isolated'}:
            continue
        if not keys:
            continue
        evidence = result.get('evidence')
        refs = {e if isinstance(e, str) else e.get('evidence_id')
                for e in (evidence if isinstance(evidence, list) else []) if isinstance(e, (str, dict))}
        if action == 'admit_evidence' and result.get('paper_id'):
            known = record['observation'].get('evidence_bindings', {})
            refs.update(e['evidence_id'] for e in next_view.get('evidence', [])
                        if e.get('paper_id') == result['paper_id'] and e['evidence_id'] not in known)
        if action == 'seek_evidence':
            admitted_papers = {
                item.get('paper_id') for item in (result.get('auto_admitted_papers') or ())
                if isinstance(item, dict) and item.get('paper_id')
            }
            if admitted_papers:
                known = record['observation'].get('evidence_bindings', {})
                refs.update(e['evidence_id'] for e in next_view.get('evidence', [])
                            if e.get('paper_id') in admitted_papers and e['evidence_id'] not in known)
                for item in (result.get('auto_admitted_papers') or ()):
                    if isinstance(item, dict) and item.get('paper_id') and int(item.get('evidence_count') or 0) > 0:
                        refs.add('paper:' + str(item['paper_id']))
            if int(result.get('new_fact_count') or 0) > 0 or int(result.get('admitted_fact_count') or 0) > 0:
                atom_id = target.get('atom_id') or result.get('atom_id')
                if atom_id:
                    refs.add('atom-facts:' + str(atom_id))
            for member in (result.get('members') or ()):
                if not isinstance(member, dict):
                    continue
                m_res = member.get('result') if isinstance(member.get('result'), dict) else member
                if int(m_res.get('new_fact_count') or 0) > 0 or int(m_res.get('admitted_fact_count') or 0) > 0:
                    atom_id = (member.get('evidence_target') or {}).get('atom_id') or member.get('atom_id') or m_res.get('atom_id')
                    if atom_id:
                        refs.add('atom-facts:' + str(atom_id))
                for item in (m_res.get('evidence') or ()):
                    if isinstance(item, str):
                        refs.add(item)
                    elif isinstance(item, dict) and item.get('evidence_id'):
                        refs.add(item['evidence_id'])
                for assessment in (m_res.get('assessments') or ()):
                    if isinstance(assessment, dict):
                        refs.update(assessment.get('evidence_refs', []))
        for assessment in result.get('assessments', []):
            refs.update(assessment.get('evidence_refs', []))
        refs.discard(None)
        task = digest([action, decision.get('target'), params.get('queries'), params.get('section_ids'),
                       params.get('document_sha256'), sorted(decision.get('evidence_refs') or ()),
                       sorted(refs), status])
        for key in keys - resolved:
            repeated[key, task] += 1
            cycle = cycles.setdefault(key, {'evidence': set(), 'searched': False})
            if action == 'seek_evidence':
                if cycle['searched'] and not cycle['evidence']:
                    unsuccessful[key] += 1
                cycle['searched'] = True
            cycle['evidence'].update(refs)
            if status in {'unavailable', 'rejected', 'exhausted'} and not cycle['evidence']:
                cycles.pop(key)
                unsuccessful[key] += 1
        # Reset only for an observable new downstream capability, never a new
        # version label. Keep independent obligations on separate counters.
        if set(after['reachable']) - set(before['reachable']):
            for key in keys:
                unsuccessful.pop(key, None)
    resolved = set(current['resolved'])
    stalled = {key for key, count in unsuccessful.items() if count >= 3
               and not cycles.get(key, {}).get('evidence')}
    stalled.update(key for (key, _), count in repeated.items() if count >= 3)
    if stalled - resolved:
        return {'code': 'evidence_progress_unconfirmed', 'count': 3,
                'obligations': sorted(stalled - resolved), 'scientific_acceptance': False}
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
    return (view.get('mandate', {}).get('idea_portfolio') or {}).get('supervision_protocol') in PROTOCOLS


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
    protocol = (loop.config.get('idea_portfolio') or {}).get('supervision_protocol')
    if protocol not in PROTOCOLS:
        return
    from ..execution.store import digest
    from ..execution.service import RuntimeControlError
    execution = loop.runtime.get_execution(loop.execution_id)
    loop.runtime.control(loop.execution_id, 'pause', expected_control_revision=execution['control_revision'],
        idempotency_key='supervision-pause:' + digest([loop.execution_id, execution['control_revision'], str(reason)]),
        reason=str(reason))
    raise RuntimeControlError('runtime_paused', str(reason),
        diagnostics={'supervision_protocol': protocol, 'reason': str(reason),
                     **(diagnostics or {}), 'scientific_acceptance': False})
