"""Task-local failure routing on the existing R2 command and attempt ledger.

Errors are observations. Only uncertainty about effects, authorization or budget
blocks the whole execution; a known failed task can be isolated while other
authorized work continues. No code-string allowlist grants retry authority.
"""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row, rows, transaction
from ..execution.service import RuntimeService

PROTOCOL = 'task-failure/v1'


def subject(decision):
    value = decision.model_dump(mode='json') if hasattr(decision, 'model_dump') else decision
    params = value.get('parameters') or {}
    targets = sorted({m['evidence_target']['atom_id'] for m in params.get('members', []) if m.get('evidence_target')})
    if params.get('evidence_target'):
        targets = [params['evidence_target']['atom_id']]
    if not targets:
        targets = [x for x in [params.get('core_target'), value.get('target_version'), value.get('target'),
                               params.get('hit_id'), params.get('identity')] if x]
    return {'action': value['action'], 'operation': params.get('core_operation') or params.get('operation') or
        params.get('status') or value.get('artifact_kind'), 'targets': sorted(set(targets))}


def basis(view, task):
    """Messages, step numbers and newly allocated job IDs cannot reset a fault."""
    keys = task['targets']
    return digest({'round': view.get('topic_core', {}).get('round_id'),
        'core_set_id': view.get('topic_core', {}).get('core_set_id'),
        'topic': (view.get('research', {}).get('topic_contract') or {}).get('version_id'),
        'evidence': {key: view.get('evidence_bindings', {}).get(key) for key in keys},
        'versions': [v for v in view.get('research', {}).get('artifacts', []) if v['version_id'] in keys]})


def history(conn):
    if not has_table(conn, 'execution_commands'):
        return []
    return [json.loads(r['result_json']) for r in rows(conn,
        "SELECT result_json FROM execution_commands WHERE kind='task_failure' ORDER BY rowid")]


def resolved(conn, failure):
    if failure.get('phase') == 'audit':
        step = row(conn, 'SELECT status,audit_json FROM policy_steps WHERE step_id=?', (failure['step_id'],))
        return bool(step and step['audit_json'] and step['status'] not in {'isolated','audit_failed'})
    job = row(conn, 'SELECT status,result FROM jobs WHERE job_id=?', (failure['job_id'],))
    outcome = json.loads(job['result'] or '{}') if job else {}
    return bool(job and job['status'] == 'done' and
                outcome.get('status') not in {'not_executed', 'isolated'} and not outcome.get('failure'))


def isolated_branch(conn, job_id):
    """Recorded task isolation permits independent routing, never acceptance."""
    from . import research_rounds
    ancestors = rows(conn, 'WITH RECURSIVE a(job_id,parent_job_id,execution_id,depth) AS ('
        'SELECT job_id,parent_job_id,execution_id,0 FROM jobs WHERE job_id=? UNION ALL '
        'SELECT j.job_id,j.parent_job_id,j.execution_id,a.depth+1 FROM jobs j JOIN a ON j.job_id=a.parent_job_id) '
        'SELECT * FROM a ORDER BY depth', (job_id,))
    latest = {failure['job_id']: failure for failure in history(conn)}
    owner = next((j for j in ancestors if j['job_id'] in latest), None)
    if owner is None:
        return False
    failure = latest[owner['job_id']]
    if (failure.get('round_id') != research_rounds.scope_id(conn) or failure.get('category') == 'integrity'
            or failure.get('side_effects') != 'recorded' or failure.get('next_action') != 'isolate_and_replan'):
        return False
    branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION '
        'SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) '
        'SELECT j.job_id,j.status,j.execution_id FROM jobs j JOIN b ON j.job_id=b.job_id', (owner['job_id'],))
    if any(j['execution_id'] != owner['execution_id'] or j['status'] in {'running','queued','paused'} for j in branch):
        return False
    for job in branch:
        nested = latest.get(job['job_id'])
        if nested and not resolved(conn, nested) and (nested.get('category') == 'integrity'
                or nested.get('side_effects') != 'recorded' or nested.get('next_action') == 'pause_for_reconciliation'):
            return False
    ids = tuple(j['job_id'] for j in branch)
    marks = ','.join('?' for _ in ids)
    if has_table(conn, 'execution_attempts') and row(conn,
            "SELECT 1 FROM execution_attempts WHERE job_id IN (" + marks + ") AND "
            "(held_microusd>0 OR transport_status IN ('dispatching','outcome_unknown') "
            "OR billing_status='billing_unknown') LIMIT 1", ids):
        return False
    if has_table(conn, 'calls') and row(conn, 'SELECT 1 FROM calls WHERE job_id IN (' + marks +
            ") AND (held_microusd>0 OR phase IN ('prepared','dispatching','unknown')) LIMIT 1", ids):
        return False
    return True


def current(conn, view):
    result = []
    for value in history(conn):
        if value['basis'] != basis(view, value['task']):
            continue
        if resolved(conn, value):
            continue
        result.append(value)
    return result


def classify(error, *, effects):
    details = getattr(error, 'diagnostics', {}) or {}
    while isinstance(details.get('original_error'), dict) and not details.get('classification'):
        details = details['original_error']
    classification = details.get('classification')
    codes = [str(getattr(error, 'code', ''))]
    nested = details
    while isinstance(nested, dict):
        codes.append(str(nested.get('code', '')))
        nested = nested.get('original_error')
    if effects == 'unknown' or any(word in code for code in codes for word in
            ('receipt', 'integrity', 'identity_conflict', 'settlement_conflict', 'output_mismatch')):
        category, next_action = 'integrity', 'pause_for_reconciliation'
    elif classification in {'schema', 'task_contract', 'correction_exhausted', 'json', 'representation'}:
        category, next_action = 'output_contract', 'bounded_replan'
    elif classification in {'scientific_revision', 'science'}:
        category, next_action = 'scientific_revision', 'revise_research'
    elif getattr(error, 'public_source_receipt', None) or getattr(error, 'source_wait', None):
        category, next_action = 'source_unavailable', 'alternate_source'
    else:
        category, next_action = 'engineering', 'isolate_and_replan'
    return {'category': category, 'next_action': next_action, 'diagnostics': details,
            'code': getattr(error, 'code', type(error).__name__), 'message': str(error), 'side_effects': effects}


def capture(conn, decision, view, error, *, job_id, step_id=None, decision_job_id=None, phase='dispatch'):
    from ..execution.context import require_job
    context = require_job(conn, job_id)
    task = subject(decision)
    binding = basis(view, task)
    descendants = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j JOIN b '
                       'ON j.parent_job_id=b.job_id) SELECT job_id FROM b', (job_id,))
    ids = {r['job_id'] for r in descendants} | {decision_job_id}
    operations = ([r for r in rows(conn, 'SELECT operation_id,job_id,profile_json FROM execution_operations') if r['job_id'] in ids]
                  if has_table(conn, 'execution_operations') else [])
    from ..execution.operations import OperationService
    from ..execution.correction import _history
    unknown = False
    corrections = 0
    for op in operations:
        saved = OperationService(conn).get(op['operation_id'])
        corrections += len(_history(conn, op['operation_id']))
        # An external side effect without a receipt cannot be isolated safely.
        unknown |= bool(json.loads(op['profile_json']).get('effect_type') and
                        saved.get('transport_status') not in {'received', 'not_sent'})
    state = classify(error, effects='unknown' if unknown else 'recorded')
    records = [r for r in history(conn) if r['task'] == task and r['basis'] == binding]
    def same_attempt(record):
        return record['step_id'] == step_id if step_id is not None else record['job_id'] == job_id
    prior = max([r['model_rounds_used'] for r in records if not same_attempt(r)] + [0])
    used = max([prior + corrections] + [r['model_rounds_used'] for r in records if same_attempt(r)])
    used = min(2, used)
    if state['next_action'] == 'bounded_replan':
        # Reserve the next planning turn now. Re-entering the same failed job
        # consumes the immutable receipt below instead of allocating another.
        state['next_action'] = 'bounded_replan' if used < 2 else 'isolate_and_replan'
        used = min(2, used+1)
    recoveries = [json.loads(r['result_json']) for r in rows(conn,
        "SELECT result_json FROM execution_commands WHERE kind='policy_technical_recovery'")]
    reactivated = [r for r in recoveries if (r.get('recovery_kind') == 'task_failure' and
                   job_id in [r.get('prior_failure', {}).get('step', {}).get(k) for k in
                              ('action_job_id','audit_job_id','decision_job_id')]) or r.get('recover_job_id') == job_id]
    suffix = ':' + str(len(reactivated)) if reactivated else ''
    value = {**state, 'protocol': PROTOCOL, 'failure_id': 'task-failure:' + job_id + suffix,
        'job_id': job_id, 'step_id': step_id, 'phase': phase, 'task': task, 'targets': task['targets'], 'basis': binding,
        'round_id': (view.get('topic_core') or {}).get('round_id'),
        'core_set_id': (view.get('topic_core') or {}).get('core_set_id'),
        'model_rounds_used': used, 'remaining_model_rounds': max(0, 2-used),
        'scientific_acceptance': False, 'user_material_required': False}
    runtime = RuntimeService(conn)
    key = value['failure_id']
    request = {'job_id': job_id, 'task': task, 'basis': binding}
    with transaction(conn):
        old = runtime._command(key, request)
        if old:
            return old
        return runtime._receipt(key, request, 'task_failure', context['execution_id'], value)


def blocked(view, action, operation, targets):
    for failure in view.get('task_failures', []):
        task = failure['task']
        if (task['action'] == action and task['operation'] == operation and
                set(task['targets']) == set(targets) and failure['next_action'] in {'isolate_and_replan', 'pause_for_reconciliation'}):
            return True
    return False


def correction_allowance(conn, operation):
    """Share original task slots across replacement steps and process restarts."""
    if not has_table(conn, 'policy_steps'):
        return 2
    job = operation['job_id']
    step = None
    member = None
    seen = set()
    while job and job not in seen:
        seen.add(job)
        step = row(conn, 'SELECT * FROM policy_steps WHERE action_job_id=? OR decision_job_id=? OR audit_job_id=?', (job, job, job))
        if step:
            break
        parent = row(conn, 'SELECT job_id,parent_job_id,kind,payload FROM jobs WHERE job_id=?', (job,))
        if parent and parent['kind'] == 'atom_evidence_batch_item':
            member = parent
        job = parent['parent_job_id'] if parent else None
    if not step or not json.loads(step['decision_json'] or '{}'):
        return 2
    decision = json.loads(step['decision_json'])
    if member:
        decision = {**decision, 'parameters': json.loads(member['payload'])}
    task = subject(decision)
    binding = basis(json.loads(step['observation_json']), task)
    previous = [r for r in history(conn) if r['task'] == task and r['basis'] == binding]
    # Slots on this action, including sibling model consumers, share the rest.
    roots = [member['job_id']] if member else [step['action_job_id'], step['decision_job_id'], step['audit_job_id']]
    job_ids = set()
    for root in filter(None, roots):
        job_ids.update(r['job_id'] for r in rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL '
            'SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) SELECT job_id FROM b', (root,)))
    reserved = max([r['model_rounds_used'] for r in previous if r['job_id'] not in job_ids] + [0])
    slots = rows(conn, "SELECT result_json FROM execution_commands WHERE kind='output_correction'")
    used = sum(json.loads(r['result_json'])['job_id'] in job_ids for r in slots)
    consumed = max([reserved + used] + [r['model_rounds_used'] for r in previous if r['job_id'] in job_ids])
    return max(0, 2 - consumed)
