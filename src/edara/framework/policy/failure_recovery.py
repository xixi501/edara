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
from ..execution.read_scope import memoized_read, scoped_read

PROTOCOL = 'task-failure/v1'

# Compatibility translation for existing producers. New producers can attach a
# category directly. Unregistered errors still have the task-isolation exit.
RESOURCE_CODES = {
    'author_not_configured', 'search_configuration_required', 'review_config_required',
    'evidence_assessment_required', 'model_config_required', 'parser_config_required', 'parser_required',
    'resource_mode_mismatch', 'credential_missing', 'workspace_mode_mismatch',
    'experiment_environment_required', 'resource_grant_required', 'resource_missing',
    'experiment_backend_required', 'environment_unprepared', 'experiment_model_unavailable',
    'resource_not_authorized', 'resource_unavailable', 'experiment_model_binding_missing',
    'experiment_model_profile_missing', 'resource_compute_pricing_missing', 'environment_unverified',
    'preparation_policy_missing', 'preparation_not_authorized',
}
REPLAN_CODES = {
    'audit_requirements_unbound', 'audit_requirement_unbound', 'conclusion_requirements_open',
    'conclusion_report_changed', 'revision_no_progress', 'run_requirements_incomplete',
    'strategy_stagnant', 'strategy_change_unverified', 'scientific_cap_exhausted', 'candidate_capacity',
    'parent_ineligible', 'candidate_ineligible', 'review_unavailable', 'invalid_artifact',
    'design_not_ready', 'proposal_review_incomplete', 'conclusion_evidence_missing', 'experiment_not_ready',
    'implementation_not_ready', 'analysis_unverified', 'writing_ineligible', 'duplicate_experiment',
    'atom_evidence_stopped', 'atom_evidence_need_conflict', 'atom_evidence_bounds_invalid',
}
CHANGED_CODES = {'stale_snapshot', 'dependency_stale', 'proposal_chain_stale', 'atom_evidence_target_stale',
                 'runtime_inputs_changed', 'stale_decision'}


def subject(decision):
    value = decision.model_dump(mode='json') if hasattr(decision, 'model_dump') else decision
    params = value.get('parameters') or {}
    targets = sorted({m['evidence_target']['atom_id'] for m in params.get('members', []) if m.get('evidence_target')})
    if params.get('evidence_target'):
        targets = [params['evidence_target']['atom_id']]
    if not targets:
        targets = [x for x in [params.get('core_target'), value.get('target_version'), value.get('target'),
                               params.get('hit_id'), params.get('identity'), params.get('paper_id'),
                               params.get('document_sha256'), params.get('novelty_version_id')] if x]
    if not targets and value['action'] == 'assess_evidence':
        targets = list(params.get('evidence_ids') or value.get('evidence_refs') or [])
        targets += list(value.get('problem_ids') or [])
    if not targets:
        targets = list(value.get('parent_versions') or [])
    return {'action': value['action'], 'operation': params.get('core_operation') or params.get('operation') or
        params.get('status') or value.get('artifact_kind'), 'targets': sorted(set(targets))}


def basis(view, task, *, include_progress=False):
    """Messages, step numbers and newly allocated job IDs cannot reset a fault."""
    keys = task['targets']
    versions = [v for v in view.get('research', {}).get('artifacts', []) if v['version_id'] in keys]
    if not include_progress:
        # Eligibility is the result of working on these materials, not a new
        # scientific input. A partial Review must not erase its own failure.
        versions = [{k: value for k, value in version.items() if k != 'eligibility'} for version in versions]
    return digest({'round': view.get('topic_core', {}).get('round_id'),
        'core_set_id': view.get('topic_core', {}).get('core_set_id'),
        'topic': (view.get('research', {}).get('topic_contract') or {}).get('version_id'),
        **({'review_rubrics': view['research']['review_rubrics']}
           if view.get('research', {}).get('review_rubrics') else {}),
        'evidence': {key: view.get('evidence_bindings', {}).get(key) for key in keys},
        'versions': versions})


def history(conn):
    if not has_table(conn, 'execution_commands'):
        return []
    return [json.loads(r['result_json']) for r in rows(conn,
        "SELECT result_json FROM execution_commands WHERE kind='task_failure' ORDER BY rowid")]


def recorded_task(conn, failure):
    """Resolve older broad failure identities from their unchanged saved action.

    Counters and original basis hashes stay on the old receipt. New menus use
    its actual parent/source scope so an unrelated candidate remains available.
    """
    task = failure['task']
    if (task['targets'] or task['action'] not in {'author_artifact', 'admit_evidence', 'seek_evidence', 'assess_evidence'}
            or not failure.get('step_id') or not has_table(conn, 'policy_steps')):
        return task
    saved = row(conn, 'SELECT decision_json FROM policy_steps WHERE step_id=?', (failure['step_id'],))
    decision = json.loads(saved['decision_json'] or '{}') if saved else {}
    return subject(decision) if decision.get('action') == task['action'] else task


@memoized_read
def _recorded_basis(conn, step_id, task, original_basis, projected_task=None):
    """Project a historical digest only after verifying its frozen observation."""
    if step_id and has_table(conn, 'policy_steps'):
        saved = row(conn, 'SELECT observation_json FROM policy_steps WHERE step_id=?', (step_id,))
        original = json.loads(saved['observation_json'] or '{}') if saved else None
        if original is not None and original_basis in {
                basis(original, task), basis(original, task, include_progress=True)}:
            return basis(original, projected_task or task)
    return original_basis


def matching(conn, failure, view, task):
    if recorded_task(conn, failure) != task:
        return False
    expected = basis(view, failure['task'])
    return failure['basis'] == expected or _recorded_basis(
        conn, failure.get('step_id'), failure['task'], failure['basis'], task) == expected


def resolved(conn, failure):
    if failure.get('phase') == 'audit':
        step = row(conn, 'SELECT status,audit_json FROM policy_steps WHERE step_id=?', (failure['step_id'],))
        return bool(step and step['audit_json'] and step['status'] not in {'isolated','audit_failed'})
    job = row(conn, 'SELECT status,result FROM jobs WHERE job_id=?', (failure['job_id'],))
    outcome = json.loads(job['result'] or '{}') if job else {}
    return bool(job and job['status'] == 'done' and
                outcome.get('status') not in {'not_executed', 'isolated'} and not outcome.get('failure'))


def stale_work(conn, run_id):
    """Find unfinished job trees of closed steps, including historical pauses."""
    if not has_table(conn, 'policy_steps'):
        return []
    candidates = rows(conn, "WITH RECURSIVE roots(step_id,job_id) AS ("
        "SELECT step_id,decision_job_id FROM policy_steps WHERE policy_run_id=? AND status='stale' UNION "
        "SELECT step_id,audit_job_id FROM policy_steps WHERE policy_run_id=? AND status='stale' UNION "
        "SELECT step_id,action_job_id FROM policy_steps WHERE policy_run_id=? AND status='stale'), "
        "branch(step_id,root_job_id,job_id) AS (SELECT step_id,job_id,job_id FROM roots WHERE job_id IS NOT NULL UNION "
        "SELECT b.step_id,b.root_job_id,j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) "
        "SELECT DISTINCT b.step_id,b.root_job_id FROM branch b JOIN jobs j ON j.job_id=b.job_id "
        "WHERE j.status NOT IN ('done','failed','completed','stopped','cancelled','stale') ORDER BY b.step_id,b.root_job_id",
        (run_id, run_id, run_id))
    # A stale global observation can still have a compatible original source
    # consumer. Let the existing continuation check reconsider that same task.
    from .atom_evidence import pending_source_step
    return [item for item in candidates if not pending_source_step(conn, {'step_id': item['step_id'], 'status': 'stale'})]


def supersede_stale_work(loop):
    """Use the original R2 supersession receipt before another task can run."""
    from ..execution.context import current_context
    from ..execution.retained_liabilities import unresolved
    from ..execution.service import RuntimeControlError
    context = current_context(loop.db.conn)
    run = row(loop.db.conn, 'SELECT execution_id FROM policy_runs WHERE policy_run_id=?', (loop.run_id,))
    if not context or not run or run['execution_id'] != context['execution_id']:
        raise RuntimeControlError('execution_job_conflict', 'Only the original Policy worker may retire its stale steps')
    for pending in stale_work(loop.db.conn, loop.run_id):
        with transaction(loop.db.conn):
            branch = rows(loop.db.conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION '
                'SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) SELECT j.job_id,j.execution_id '
                'FROM jobs j JOIN b ON j.job_id=b.job_id', (pending['root_job_id'],))
            if any(j['execution_id'] != context['execution_id'] for j in branch):
                raise RuntimeControlError('execution_job_conflict', 'Stale work must retain its original execution')
            if unresolved(loop.db.conn, job_ids=[j['job_id'] for j in branch]):
                raise RuntimeControlError('outcome_unknown', 'Reconcile the original operation before retiring a stale step')
            loop.runtime.supersede_scientific_work(pending['root_job_id'], context['owner_token'], context['control_revision'],
                reason='Original Policy step is stale; preserve its responses and costs, then reobserve')


def isolated_branch(conn, job_id):
    """Recorded task-local recovery permits independent routing, never acceptance."""
    from . import research_rounds
    ancestors = rows(conn, 'WITH RECURSIVE a(job_id,parent_job_id,execution_id,depth) AS ('
        'SELECT job_id,parent_job_id,execution_id,0 FROM jobs WHERE job_id=? UNION ALL '
        'SELECT j.job_id,j.parent_job_id,j.execution_id,a.depth+1 FROM jobs j JOIN a ON j.job_id=a.parent_job_id) '
        'SELECT * FROM a ORDER BY depth', (job_id,))
    latest = {failure['job_id']: failure for failure in history(conn)}
    owner = next((j for j in ancestors if j['job_id'] in latest), None)
    if owner is None:
        return False
    def replannable(failure):
        return (failure.get('category') not in {'integrity', 'authorization'}
                and failure.get('side_effects') == 'recorded'
                and failure.get('next_action') in {'isolate_and_replan', 'bounded_replan',
                    'observe_and_choose', 'alternate_source', 'revise_research'})
    failure = latest[owner['job_id']]
    if failure.get('round_id') != research_rounds.scope_id(conn) or not replannable(failure):
        return False
    branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION '
        'SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) '
        'SELECT j.job_id,j.status,j.execution_id FROM jobs j JOIN b ON j.job_id=b.job_id', (owner['job_id'],))
    if any(j['execution_id'] != owner['execution_id'] or j['status'] in {'running','queued','paused'} for j in branch):
        return False
    for job in branch:
        nested = latest.get(job['job_id'])
        if nested and not resolved(conn, nested) and not replannable(nested):
            return False
    ids = tuple(j['job_id'] for j in branch)
    from ..execution.retained_liabilities import unresolved
    return not unresolved(conn, job_ids=ids, include_not_sent=True)


def current(conn, view):
    result = []
    from .route_continuation import repaired_failure_ids
    repaired = repaired_failure_ids(conn)
    for value in history(conn):
        if not matching(conn, value, view, recorded_task(conn, value)):
            continue
        if resolved(conn, value):
            continue
        projected = {**value, 'task': recorded_task(conn, value)}
        if value['failure_id'] in repaired:
            projected.update(next_action='observe_and_choose', engineering_repair_authorized=True)
        elif (value.get('phase') == 'dispatch' and value.get('category') == 'source_unavailable'
                and value.get('next_action') == 'alternate_source'
                and projected['task']['action'] == 'admit_evidence'
                and len(projected['task']['targets']) == 1 and isolated_branch(conn, value['job_id'])):
            from .source_reading import source_retry_basis
            retry = source_retry_basis(conn, projected['task']['targets'][0])
            if retry is not None:
                # A due receipt is new technical input under the existing GET
                # bound. Do not let task isolation veto its own retry authority.
                # This is a read projection; the original failure stays intact.
                projected.update(next_action='observe_and_choose', public_source_retry=retry)
        result.append(projected)
    return result


def classify(error, *, effects, task=None):
    details = getattr(error, 'diagnostics', {}) or {}
    while isinstance(details.get('original_error'), dict) and not details.get('classification'):
        details = details['original_error']
    classification = details.get('classification')
    codes = [str(getattr(error, 'code', ''))]
    nested = details
    while isinstance(nested, dict):
        codes.append(str(nested.get('code', '')))
        nested = nested.get('original_error')
    code = getattr(error, 'code', None)
    if effects == 'unknown' or classification == 'integrity' or code == 'upload_hash_mismatch' or any(word in code for code in codes for word in
            ('receipt', 'integrity', 'identity_conflict', 'settlement_conflict', 'output_mismatch')):
        category, next_action = 'integrity', 'pause_for_reconciliation'
    elif classification in {'schema', 'task_contract', 'correction_exhausted', 'json', 'representation', 'output_contract'}:
        category, next_action = 'output_contract', 'bounded_replan'
    elif classification in {'scientific_revision', 'science'}:
        category, next_action = 'scientific_revision', 'revise_research'
    elif classification == 'source_unavailable' or getattr(error, 'public_source_receipt', None) or getattr(error, 'source_wait', None) or (
            (task or {}).get('action') == 'admit_evidence' and code in {'pdf_url_missing', 'document_missing', 'upload_missing'}):
        category, next_action = 'source_unavailable', 'alternate_source'
    elif classification == 'authorization' or code in RESOURCE_CODES:
        category, next_action = 'authorization', 'request_configuration'
    elif classification == 'state_changed' or code in CHANGED_CODES:
        category, next_action = 'state_changed', 'observe_and_choose'
    elif code in REPLAN_CODES:
        category, next_action = 'research_precondition', 'bounded_replan'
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
        unknown |= bool((saved.get('transport_status') in {'dispatching', 'outcome_unknown'} and not saved.get('raw'))
                        or saved.get('billing_status') == 'billing_unknown')
        # An external side effect without a receipt cannot be isolated safely.
        unknown |= bool(json.loads(op['profile_json']).get('effect_type') and
                        saved.get('transport_status') not in {'received', 'not_sent'})
    state = classify(error, effects='unknown' if unknown else 'recorded', task=task)
    records = [r for r in history(conn) if matching(conn, r, view, task)]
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
        if value['side_effects'] == 'recorded' and value['next_action'] in {
                'isolate_and_replan', 'bounded_replan', 'alternate_source'}:
            # Retire the whole failed branch before unrelated work is offered.
            # The native receipt fences late claims and lets the shared queue
            # release only unclaimed operations; sent/unknown work is retained.
            runtime.supersede_scientific_work(job_id, context['owner_token'], context['control_revision'],
                reason='Task-local failure: ' + value['code'])
        return runtime._receipt(key, request, 'task_failure', context['execution_id'], value)


def blocked(view, action, operation, targets):
    for failure in view.get('task_failures', []):
        task = failure['task']
        if (task['action'] == action and task['operation'] == operation and
                set(task['targets']) == set(targets) and failure['next_action'] in {'isolate_and_replan', 'pause_for_reconciliation', 'alternate_source'}):
            return True
    return False


@memoized_read
def _step_jobs(conn):
    # The frozen observation can be large. Map the small identities once per
    # snapshot, then load only the matched row instead of scanning it per ancestor.
    return {item[key]: item['step_id'] for item in rows(conn,
        'SELECT step_id,action_job_id,decision_job_id,audit_job_id FROM policy_steps')
        for key in ('action_job_id', 'decision_job_id', 'audit_job_id') if item[key]}


@scoped_read
def correction_allowance(conn, operation):
    """Share original task slots across replacement steps and process restarts."""
    capacity = operation.get('request', {}).get('capacity_recovery')
    intrinsic = 2
    if not capacity:
        from ..execution.shape_recovery import slot_limit
        intrinsic = slot_limit(conn, operation)
    if capacity:
        from ..execution.correction import _history
        intrinsic = max(0, 2 - capacity['correction_number'] - len(_history(conn, operation['operation_id'])))
    # R1 already gives each independent reviewer an immutable slot and reuses
    # that slot across executions. Its sibling opinions are separate tasks,
    # not retries of this output. Keep the existing two original-output slots;
    # do not grant another generation of a completed scientific opinion.
    origin = operation
    if capacity:
        from ..execution.operations import OperationService
        origin = OperationService(conn).get(capacity['origin_operation_id']) or operation
    if has_table(conn, 'research_review_attempts') and row(conn,
            'SELECT attempt_id FROM research_review_attempts WHERE job_id=?', (origin['job_id'],)):
        from ..execution.correction import _history
        from ..execution.review_reference_recovery import _limit as ref_slot_limit
        limit = max(intrinsic, ref_slot_limit(conn, origin)) if not capacity else intrinsic
        return min(limit, max(0, limit - len(_history(conn, operation['operation_id']))))
    if not has_table(conn, 'policy_steps'):
        return intrinsic
    job = operation['job_id']
    step = None
    member = None
    seen = set()
    owners = _step_jobs(conn)
    while job and job not in seen:
        seen.add(job)
        step = row(conn, 'SELECT * FROM policy_steps WHERE step_id=?', (owners[job],)) if job in owners else None
        if step:
            break
        parent = row(conn, 'SELECT job_id,parent_job_id,kind,payload FROM jobs WHERE job_id=?', (job,))
        if parent and parent['kind'] == 'atom_evidence_batch_item':
            member = parent
        job = parent['parent_job_id'] if parent else None
    if not step:
        return intrinsic
    decision = json.loads(step['decision_json'] or '{}')
    if not decision:
        offer = json.loads(step['offer_json'] or '{}')
        decision = {'action': offer.get('action', 'policy_selection'),
                    'artifact_kind': offer.get('artifact_kind'), 'target_version': offer.get('target_version'),
                    'parameters': offer.get('parameters', {})}
    if member:
        decision = {**decision, 'parameters': json.loads(member['payload'])}
    task = subject(decision)
    view = json.loads(step['observation_json'])
    previous = [r for r in history(conn) if matching(conn, r, view, task)]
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
    return min(intrinsic, max(0, intrinsic - consumed))
