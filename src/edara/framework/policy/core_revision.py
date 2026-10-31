"""Bounded pre-Idea portfolio revision using CoreDraft, CoreReview and R2 receipts."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row, rows
from ..execution.service import RuntimeService

PROTOCOL = 'core-set-revision/v1'


def context(conn, core):
    from . import topic_core as tc, research_scope as scope
    rid = core['round_id']
    if has_table(conn, 'research_versions') and row(conn,
            "SELECT 1 FROM research_versions WHERE kind='idea' AND json_extract(provenance_json,'$.round_id')=?", (rid,)):
        return None
    proposals = {r['call_id'] for r in tc.records(conn, round_id=rid, kind='core_draft') if tc._material(r).get('core_recovery')}
    if has_table(conn, 'execution_commands'):
        for rejected in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='core_proposal_rejected'"):
            value = json.loads(rejected['result_json'])
            if value['round_id'] == rid:
                proposals.add(value['operation_id'])
    reasons = []
    for member in tc._members(core):
        atom = member['atom_id']
        usage = scope.core_usage(conn, atom, round_id=rid)
        bounds = scope.current(conn, round_id=rid)
        if bounds and usage['latest_verdict'] not in {'sufficient', 'gap'}:
            # Spending the final search round still leaves its independent
            # evaluation. An older needs_more verdict cannot discard new work.
            if (usage['queries'] >= bounds['per_core']['min_queries'] and
                    usage['evaluations'] < min(usage['rounds'], bounds['per_core']['max_evaluations'])):
                assessment = tc._latest(conn, 'core_exploration', round_id=rid, target_id=atom)
                exploration = tc._material(assessment).get('exploration', {}) if assessment else {}
                evaluated = {turn['job_id'] for need in exploration.get('reuse_manifest', {}).get('needs', [])
                             for turn in need.get('rounds', []) if turn.get('status') == 'done'}
                if len(evaluated) < usage['rounds']:
                    continue
            allowance = scope.query_contract(bounds, usage, scope.stage_usage(conn, round_id=rid))
            if allowance['blocking_reason'] in {'atom_evidence_evaluation_limit', 'atom_evidence_core_round_limit', 'atom_evidence_query_limit'}:
                reasons.append({'atom_id': atom, 'reason': allowance['blocking_reason'], 'usage': usage,
                                'scientific_rejection': False})
    # Task isolation is a technical constraint, not a negative scientific vote.
    if has_table(conn, 'execution_commands'):
        for saved in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='task_failure'"):
            failure = json.loads(saved['result_json'])
            from .failure_recovery import resolved
            if resolved(conn, failure):
                continue
            if failure.get('round_id') == rid and failure.get('core_set_id') == core['record_id'] and failure.get('next_action') == 'isolate_and_replan':
                for atom in failure.get('targets', []):
                    if atom in {m['atom_id'] for m in tc._members(core)}:
                        reasons.append({'atom_id': atom, 'reason': failure['category'], 'scientific_rejection': False,
                                        'failure_id': failure['failure_id']})
    if not reasons:
        return None
    return {'protocol': PROTOCOL, 'round_id': rid, 'previous_core_set_id': core['record_id'],
            'previous_draft': core['result'], 'reasons': reasons, 'proposal_number': len(proposals) + 1,
            'required_noncore_ids': sorted({reason['atom_id'] for reason in reasons}),
            'remaining_proposals': max(0, 2-len(proposals)), 'retain_research_allowances': True}


def pending(conn, core):
    from . import topic_core as tc
    latest = tc._latest(conn, 'core_draft', round_id=core['round_id'])
    recovery = tc._material(latest).get('core_recovery') if latest else None
    return latest if recovery and recovery['previous_core_set_id'] == core['record_id'] and latest['record_id'] != core['record_id'] else None


def validate_change(result, recovery):
    if not recovery:
        return
    before = {m['atom_id']: m for m in recovery['previous_draft']['items']}
    after = {m['atom_id']: m for m in result['items']}
    old = {key for key, item in before.items() if item['role'] == 'core'}
    new = {key for key, item in after.items() if item['role'] == 'core'}
    if old == new:
        raise FrameworkError('revision_no_progress', 'A CoreSet recovery must change membership, not resubmit the same portfolio')
    # The packet, not today's code, owns the requirement. Previously frozen
    # proposals remain readable under their original membership-only contract.
    blocked = new & set(recovery.get('required_noncore_ids', []))
    if blocked:
        raise FrameworkError('revision_no_progress',
            'Exhausted or isolated cores must become supporting or excluded; '
            'adding other cores cannot restore their eligibility: ' + ', '.join(sorted(blocked)))
    if recovery['proposal_number'] > 2:
        raise FrameworkError('core_revision_exhausted', 'The original round already used both CoreSet revision proposals')
    covered = {rq for key in new for rq in after[key]['rq_ids']}
    lost = {rq for key in old-new for rq in before[key]['rq_ids']} - covered
    if not lost <= {g['rq_id'] for g in result['coverage_gaps']}:
        raise FrameworkError('core_revision_coverage', 'Removing a core must disclose every newly uncovered research question')


def reject_unchanged(conn, packet, operation_id, job_id):
    """An unchanged paid proposal still consumes one of the two proposals."""
    from . import topic_core as tc
    recovery = packet['review_packet']['artifact'].get('core_recovery')
    if not recovery:
        return
    runtime = RuntimeService(conn)
    key = 'core-proposal-rejected:' + operation_id
    value = {'protocol': PROTOCOL, 'round_id': packet['round_id'], 'operation_id': operation_id,
             'previous_core_set_id': recovery['previous_core_set_id'], 'packet_sha256': packet['packet_sha256'],
             'proposal_number': recovery['proposal_number'], 'reason': 'revision_no_progress'}
    from ..execution.store import transaction
    with transaction(conn):
        if runtime._command(key, value):
            return
        if packet != tc.action_packet(conn, 'core_draft'):
            raise FrameworkError('core_revision_binding', 'An exhausted or stale proposal cannot acquire another revision slot')
        execution = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))['execution_id']
        runtime._receipt(key, value, 'core_proposal_rejected', execution, value)


def _compatible(old_packet, new_packet):
    """Individual exploration can survive a separately reviewed portfolio change."""
    old, new = (p['review_packet'] for p in (old_packet, new_packet))
    if any(old.get(k) != new.get(k) for k in ('allowed_rq_ids', 'topic')):
        return False
    a, b = old['artifact'], new['artifact']
    if any(a.get(k) != b.get(k) for k in ('target', 'exploration', 'core_portfolio')):
        return False
    atom = b['target']['atom_id']
    def source_basis(material):
        unit = next(x for x in material['atoms'] if x['atom_id'] == atom)
        return unit, [s for s in material['sources'] if s.get('paper_id') == unit.get('paper_id')]
    return source_basis(a) == source_basis(b)


def activate(conn, draft, review_id):
    from . import topic_core as tc
    from .topic_core_contracts import validate_exploration
    recovery = tc._material(draft).get('core_recovery')
    if not recovery:
        return
    validate_change(draft['result'], recovery)
    old = tc.approved_set(conn, round_id=draft['round_id'], core_set_id=recovery['previous_core_set_id'])
    if old is None:
        raise FrameworkError('core_revision_binding', 'CoreSet revision lost its accepted predecessor')
    before = {m['atom_id']: m for m in tc._members(old)}
    after = {m['atom_id']: m for m in tc._members(draft)}
    runtime = RuntimeService(conn)
    execution = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (draft['job_id'],))['execution_id']
    value = {'protocol': PROTOCOL, 'previous_core_set_id': old['record_id'], 'core_set_id': draft['record_id'],
             'review_id': review_id, 'retained': sorted(before.keys() & after.keys()),
             'removed': sorted(before.keys() - after.keys()), 'added': sorted(after.keys() - before.keys()),
             'coverage_gaps': draft['result']['coverage_gaps'], 'reasons': recovery['reasons'],
             'round_id': draft['round_id'], 'reset_allowances': False}
    runtime._receipt('core-set-activation:' + draft['record_id'], value, 'core_set_activation', execution, value)
    for atom in before.keys() & after.keys():
        # Portfolio rationale is independently reviewed with the new CoreSet.
        # It is not new target evidence. All scientific member constraints and
        # the exact target/material comparison below still bind reuse.
        if ({k: v for k, v in before[atom].items() if k != 'reason'} !=
                {k: v for k, v in after[atom].items() if k != 'reason'}):
            continue
        assessment = tc._latest(conn, 'core_exploration', round_id=draft['round_id'], target_id=atom)
        if not assessment or assessment['status'] not in {'sufficient', 'gap', 'needs_more'}:
            continue
        packet = tc.action_packet(conn, 'core_exploration', atom)
        if not _compatible(assessment['packet'], packet):
            continue
        validate_exploration(assessment['result'], packet)
        fact = {'protocol': PROTOCOL, 'core_set_id': draft['record_id'], 'assessment_id': assessment['record_id'],
                'atom_id': atom, 'source_packet_sha256': assessment['packet_sha256'],
                'target_packet_sha256': packet['packet_sha256'], 'result_sha256': digest(assessment['result'])}
        runtime._receipt('core-assessment-reuse:' + draft['record_id'] + ':' + atom, fact,
                         'core_assessment_reuse', execution, fact)


def reusable(conn, core_id, assessment, *, packet=None):
    if not assessment or not has_table(conn, 'execution_commands'):
        return None
    saved = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                ('core-assessment-reuse:' + core_id + ':' + assessment['target_id'],))
    if not saved:
        return None
    fact = json.loads(saved['result_json'])
    if (fact['assessment_id'] != assessment['record_id'] or fact['source_packet_sha256'] != assessment['packet_sha256']
            or fact['result_sha256'] != digest(assessment['result']) or fact['core_set_id'] != core_id):
        return None
    if packet is not None and (fact['target_packet_sha256'] != packet['packet_sha256'] or not _compatible(assessment['packet'], packet)):
        return None
    return fact
