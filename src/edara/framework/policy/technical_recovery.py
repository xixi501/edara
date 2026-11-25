"""Explicit, receipt-bound technical recovery in the original R2 execution.

Recognizes a verified Policy decision followed by a local preparation binding
failure, or captured source acquisition failures with reusable paid siblings.
The command preserves failure evidence and leaves the execution paused.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.context import current_context
from ..execution.correction import consumed_output_receipt
from ..execution.operations import OperationService
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..execution.read_scope import scoped_read
from .offers import offer_to_decision, offers_from_view
from .research_observation import scientific_binding, snapshot
from .selection_packet import verify_saved_selection

PROTOCOL = 'policy-technical-recovery/v1'
KIND = 'policy_technical_recovery'
CLIENT_FAILURES = {
    'Live experiment authors and verifiers require the bound R2 model client',
    'Experimental clients must belong to this research database',
}


def _require(condition, code, message):
    if not condition:
        raise FrameworkError(code, message)


def task_binding(view, decision):
    members = decision.get('parameters', {}).get('members') or [decision.get('parameters', {})]
    targets = sorted({m['evidence_target']['atom_id'] for m in members if m.get('evidence_target')})
    return {'topic': (view.get('research', {}).get('topic_contract') or {}).get('version_id'),
        'core_set_id': (view.get('topic_core') or {}).get('core_set_id'),
        'targets': {key: view.get('evidence_bindings', {}).get(key) for key in targets},
        'usage': {key: (view.get('core_evidence_budget') or {}).get('usage', {}).get(key) for key in targets},
        'stage': (view.get('core_evidence_budget') or {}).get('stage'),
        'needs': [n for n in view.get('atom_evidence_needs', []) if n['target']['atom_id'] in targets]}


def _checked(conn, execution_id):
    runtime = RuntimeService(conn)
    execution = runtime.get_execution(execution_id)
    if execution and execution['status'] in {'completed', 'stopped'}:
        from .route_continuation import preview as route_preview
        return route_preview(conn, execution_id)
    closed = _closed_step_preview(conn, execution) if execution else None
    if closed is not None:
        return closed
    batch = _batch_failure_preview(conn, execution) if execution else None
    if batch is not None:
        return batch
    local = _task_failure_preview(conn, execution) if execution else None
    if local is not None:
        return local
    if execution and execution['status'] in {'paused','waiting'}:
        from ..experiments.tasks import recovery_preview
        return recovery_preview(conn,execution_id)
    _require(execution and execution['status'] == 'failed' and execution['desired_control'] == 'run',
             'technical_recovery_state', 'Only an uncontrolled failed execution can be recovered')
    _require(current_context(conn) is None, 'technical_recovery_human_required', 'Recovery cannot run inside a worker')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id,expires_at FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'], 'runtime_owned', 'The previous owner must be released')
    config = execution['config']
    _require(digest(config) == execution['config_sha256'], 'technical_recovery_binding', 'Frozen execution configuration identity differs')
    source_recovery=config.get('authorization_scope')=='research_plan'
    _require(execution['command'].get('kind') == 'policy' and (source_recovery or config.get('authorization_scope') == 'preparation'
             and config.get('preparation', {}).get('schema_version') == 'experiment-preparation/v1'),
             'technical_recovery_scope', 'Only bounded Policy preparation or source acquisition recovery is supported')
    runs = rows(conn, 'SELECT * FROM policy_runs WHERE execution_id=?', (execution_id,))
    _require(len(runs) == 1, 'technical_recovery_binding', 'Exactly one original Policy run is required')
    run = runs[0]
    step = row(conn, 'SELECT * FROM policy_steps WHERE policy_run_id=? ORDER BY step DESC LIMIT 1', (run['policy_run_id'],))
    _require(step and step['status'] == 'failed' and (step['action']=='seek_evidence' if source_recovery else
             step['action'] == 'implement_experiment' and step['error'] in CLIENT_FAILURES) and not step['audit_job_id'],
             'technical_recovery_failure', 'No supported local failure is available for the original Policy action')
    root = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (execution_id,))
    result = json.loads(root['result'] or '{}')
    _require(result.get('status') == 'dispatch_failed' and result.get('error') == step['error'],
             'technical_recovery_failure', 'The root failure must match its original failed action')
    branch = rows(conn, 'WITH RECURSIVE branch(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j '
                  'JOIN branch b ON j.parent_job_id=b.job_id) SELECT j.* FROM jobs j JOIN branch b ON j.job_id=b.job_id',
                  (step['action_job_id'],))
    from ..experiments.tasks import identity as task_identity
    task_branch = rows(conn,'WITH RECURSIVE branch(job_id) AS (SELECT job_id FROM jobs WHERE job_id=? UNION ALL SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) SELECT j.* FROM jobs j JOIN branch b ON j.job_id=b.job_id',
                       (task_identity(execution_id,step['target']),))
    branch=list({j['job_id']:j for j in [*branch,*task_branch]}.values())
    def uncommitted(j):
        state=json.loads(j['result'] or '{}')
        return not j['result'] or j['kind']=='experiment_preparation' and state.get('task_state')=='waiting' and state.get('wait_reason')=='technical'
    _require(branch and all(j['execution_id'] == execution_id and (j['status'] not in {'running','queued'} if source_recovery else
             j['status'] in {'failed', 'blocked','waiting'} and uncommitted(j)) for j in branch),
             'technical_recovery_action_started', 'Action descendants are not quiescent or exceed the supported recovery scope')
    ids = {j['job_id'] for j in branch}
    operations = rows(conn, 'SELECT operation_id,job_id FROM execution_operations WHERE execution_id=?', (execution_id,))
    _require(source_recovery or not any(o['job_id'] in ids for o in operations), 'technical_recovery_action_started',
             'Existing action operations require original-response recovery, not pre-send recovery')
    if not source_recovery and has_table(conn, 'execution_continuations'):
        _require(not any(row(conn, 'SELECT 1 FROM execution_continuations WHERE job_id=?', (identity,)) for identity in ids),
                 'technical_recovery_action_started', 'Continued action operations require their original recovery path')
    job = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (step['decision_job_id'],))
    _require(job and job['execution_id'] == execution_id and job['status'] == 'done',
             'technical_recovery_decision', 'The original completed Policy job is required')
    calls = [o for o in operations if o['job_id'] == job['job_id']]
    _require(len(calls) == 1, 'technical_recovery_decision', 'Exactly one original Policy operation is required')
    operation = OperationService(conn).get(calls[0]['operation_id'])
    _require(digest(operation['profile']) == digest(config.get('policy_model_config')),
             'technical_recovery_decision', 'Original Policy profile differs from the frozen execution')
    _require(operation['billing_status'] == 'settled' and operation['raw'],
             'technical_recovery_decision', 'The original Policy response must be captured and settled')
    frozen = json.loads(job['payload']); observation = frozen['observation']
    verify_saved_selection(operation['request'], offers_from_view(observation), observation, frozen.get('repair_error'))
    proof = consumed_output_receipt(conn, operation['operation_id'], job_id=job['job_id'])
    selection = json.loads(step['selection_json']); decision = json.loads(step['decision_json'])
    _require(proof['result'] == selection and offer_to_decision(json.loads(step['offer_json']), selection).model_dump(mode='json') == decision,
             'technical_recovery_decision', 'The decision must exactly compile from the original paid selection')
    current = snapshot(conn, protocol=config.get('policy_protocol'), research_scope=config.get('research_scope'),
                       search_limits=config.get('search_limits'), execution_id=execution_id)
    binding = scientific_binding(observation)
    preflight = None
    if source_recovery and not any(o['job_id'] in ids for o in operations) and not any(
            row(conn, 'SELECT 1 FROM policy_evidence_rounds WHERE job_id=?', (identity,))
            for identity in ids if has_table(conn, 'policy_evidence_rounds')):
        from .research_scope import validate_decision_queries
        try:
            validate_decision_queries(offer_to_decision(json.loads(step['offer_json']), selection), observation)
        except FrameworkError as error:
            if getattr(error, 'diagnostics', {}).get('correctable'):
                preflight = error.diagnostics
    if preflight:
        from ..execution.correction import _history, _origin, _preview_quote, PROTOCOL as CORRECTION_PROTOCOL
        _require(len(_history(conn, operation['operation_id'])) < 2, 'technical_recovery_exhausted',
                 'The original selection has exhausted its shared correction allowance')
        binding_matches = task_binding(observation, decision) == task_binding(current, decision)
        op, contract, original, locked = _origin(conn, operation['operation_id'])
        history = rows(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND processor_version LIKE ? ORDER BY processor_version',
                       (op['operation_id'], CORRECTION_PROTOCOL + ':%'))
        correction_quote = _preview_quote(conn, op, contract, original, locked, history,
                                         len(_history(conn, op['operation_id'])), consumer_diagnostics=preflight)
        _require(not correction_quote.get('budget_blockers'), 'budget_exceeded', 'Remaining output correction does not fit the original budget scopes')
    elif source_recovery:
        from .atom_evidence import continuation
        from .source_reading import acquisition_failure
        from ..execution.retained_liabilities import preview as liability_preview
        preserved=liability_preview(conn,{k:v for k,v in config.items() if k!='engineering_predecessor_execution_id'})
        _require(preserved['valid'],'technical_recovery_liability','Unresolved delivery cannot be skipped as source acquisition')
        download_failures=[j for j in branch if j['kind']=='admission_download' and j['status']=='blocked']
        _require(download_failures,'technical_recovery_failure','No captured source-local failure is available')
        allowed={j['job_id'] for j in branch if j['status'] in {'done','partial'}}
        by_id={j['job_id']:j for j in branch}
        for download in download_failures:
            parent=by_id.get(download['parent_job_id'])
            hit=json.loads((parent or {}).get('payload') or '{}').get('hit_id')
            _require(parent and acquisition_failure(conn,parent['job_id'],hit,download_job_id=download['job_id']),
                     'technical_recovery_failure','Only exact captured public download failures may be skipped')
            cursor=download['job_id']
            while cursor in by_id:
                allowed.add(cursor);cursor=by_id[cursor]['parent_job_id']
        _require(ids<=allowed,'technical_recovery_action_started','Another failed action requires its own recovery')
        _require(any(j['error']==step['error'] for j in download_failures),'technical_recovery_failure',
                 'Root failure must match its captured download failure')
        binding_matches=continuation(conn,step['action_job_id'],decision,observation,current)
    else:
        binding_matches=binding == scientific_binding(current)
    _require(binding_matches, 'technical_recovery_science_changed',
             'Scientific bindings changed; the old decision cannot be silently reused')
    from .validator import require_valid
    require_valid(offer_to_decision(json.loads(step['offer_json']), selection), observation,
                  allow_new_version=bool(config.get('allow_new_version', False)),
                  remaining_microusd=execution['budget']['available_microusd'])
    from .action_contract import require_decision
    require_decision(decision, observation if source_recovery else current)
    budget = {'topic': runtime.budget(), 'execution': execution['budget']}
    _require(all(not b['blocked'] and (source_recovery or b['outstanding_hold_microusd'] == 0) and b['available_microusd'] > 0 for b in budget.values()),
             'technical_recovery_liability', 'No unknown or in-flight liabilities may be bypassed')
    from ..experiments.bindings import effective_config
    effective = effective_config(conn, execution_id=execution_id)
    prior = {'root_job': {k: root[k] for k in ('status','error','result','finished_at')},
             'execution_error': execution['error'],
             'policy_run': {k: run[k] for k in ('status','error','ended_at')},
             'step': {k: step[k] for k in ('step_id','status','error','result_json','selection_json','decision_json','action_job_id')},
             'jobs': [{k: j[k] for k in ('job_id','status','error','result','finished_at')} for j in branch]}
    value = {'protocol': PROTOCOL, 'execution_id': execution_id, 'policy_run_id': run['policy_run_id'],
        'step_id': step['step_id'], 'control_revision': execution['control_revision'],
        'config_sha256': execution['config_sha256'], 'effective_config_sha256': digest(effective),
        'decision_sha256': digest(decision), 'scientific_binding_sha256': digest(task_binding(current, decision) if preflight else scientific_binding(current) if source_recovery else binding),
        **({'recovery_kind':'task_preflight', 'diagnostics':preflight, 'remaining_corrections':2-len(_history(conn, operation['operation_id'])),
            'correction_quote':correction_quote, 'next_action':'revalidate_original_selection'} if preflight else
           {'recovery_kind':'atom_source_acquisition'} if source_recovery else {}),
        'policy_operation_id': operation['operation_id'], 'request_hash': operation['request_hash'],
        'raw_id': operation['raw']['raw_id'], 'raw_hash': operation['raw']['raw_hash'],
        'action_inputs': {j['job_id']: digest(json.loads(j['payload'])) for j in branch},
        'budgets': budget, 'prior_failure': prior,
        'projection_change': {'old_run_requirements': observation.get('run_requirements', {}).get('completed'),
                              'current_run_requirements': current.get('run_requirements', {}).get('completed'),
                              'scientific_content_changed': False},
        'worker_started': False, 'next_control': 'resume', 'applied_state': 'paused'}
    return {**value, 'preview_id': digest(value), 'applicable': True, 'blocking_reasons': []}


def _batch_failure_preview(conn, execution):
    """Resume a failed member without rewriting a published partial batch."""
    if execution['status'] not in {'failed', 'waiting', 'paused'} or execution['desired_control'] == 'stop' or not has_table(conn, 'policy_steps'):
        return None
    from .failure_recovery import history, resolved, basis
    from .atom_evidence import continuation
    config = execution['config']
    candidates = []
    seen = set()
    for failure in reversed(history(conn)):
        if failure['job_id'] in seen:
            continue
        seen.add(failure['job_id'])
        job = row(conn, "SELECT * FROM jobs WHERE job_id=? AND kind='atom_evidence_batch_item' AND execution_id=?",
                  (failure['job_id'], execution['execution_id']))
        if job and not resolved(conn, failure):
            candidates.append((failure, job))
    if not candidates:
        return None
    current = snapshot(conn, protocol=config.get('policy_protocol'), research_scope=config.get('research_scope'),
                       search_limits=config.get('search_limits'), execution_id=execution['execution_id'])
    for failure, job in candidates:
        if failure['basis'] != basis(current, failure['task']):
            continue
        step = row(conn, 'WITH RECURSIVE ancestry(job_id,parent_job_id) AS (SELECT job_id,parent_job_id FROM jobs '
            'WHERE job_id=? UNION ALL SELECT j.job_id,j.parent_job_id FROM jobs j JOIN ancestry a ON j.job_id=a.parent_job_id) '
            'SELECT s.* FROM policy_steps s JOIN ancestry a ON s.action_job_id=a.job_id ORDER BY s.step DESC LIMIT 1', (job['job_id'],))
        if not step:
            continue
        decision, before = json.loads(step['decision_json']), json.loads(step['observation_json'])
        if not continuation(conn, step['action_job_id'], decision, before, current):
            continue
        _require(current_context(conn) is None, 'technical_recovery_human_required', 'Apply recovery outside the worker')
        runtime = RuntimeService(conn); runtime.assert_quiescent()
        _require(digest(config) == execution['config_sha256'], 'technical_recovery_binding', 'Frozen configuration identity differs')
        owner = row(conn, 'SELECT owner_id FROM execution_owner WHERE singleton=1')
        _require(not owner or not owner['owner_id'], 'runtime_owned', 'The previous owner must be released')
        _require(failure['side_effects'] != 'unknown' and failure['next_action'] != 'pause_for_reconciliation',
                 'technical_recovery_integrity', 'Reconcile uncertain effects before batch recovery')
        branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j JOIN b '
                      'ON j.parent_job_id=b.job_id) SELECT j.* FROM jobs j JOIN b ON j.job_id=b.job_id', (step['action_job_id'],))
        _require(all(j['execution_id'] == execution['execution_id'] and j['status'] not in {'running','queued'} for j in branch),
                 'technical_recovery_action_started', 'All original batch jobs must be quiescent')
        for item in branch:
            runtime.check_job_dependencies(item['job_id'])
        budgets = {'topic': runtime.budget(), 'execution': execution['budget']}
        _require(all(not b['blocked'] and b['available_microusd'] > 0 for b in budgets.values()),
                 'technical_recovery_liability', 'Budget or unresolved delivery prevents batch recovery')
        from ..experiments.bindings import effective_config
        value = {'protocol': PROTOCOL, 'recovery_kind': 'batch_member', 'execution_id': execution['execution_id'],
            'policy_run_id': step['policy_run_id'], 'step_id': step['step_id'], 'control_revision': execution['control_revision'],
            'config_sha256': execution['config_sha256'], 'effective_config_sha256': digest(effective_config(conn,execution_id=execution['execution_id'])),
            'decision_sha256': digest(decision), 'recover_job_id': job['job_id'], 'batch_job_id': job['parent_job_id'],
            'action_inputs': {j['job_id']: digest(json.loads(j['payload'])) for j in branch},
            'budgets': budgets, 'remaining_corrections': failure['remaining_model_rounds'], 'diagnostics': failure,
            'prior_failure': {'step': step, 'jobs': [{k:j[k] for k in ('job_id','status','error','result','finished_at')} for j in branch],
                'root_job': row(conn,'SELECT status,error,result,finished_at FROM jobs WHERE job_id=?',(execution['execution_id'],))},
            'next_action': 'resume_original_batch_member', 'worker_started': False,
            'next_control': 'resume', 'applied_state': 'paused', 'reset_recovery_count': False}
        return {**value, 'preview_id': digest(value), 'applicable': True, 'blocking_reasons': []}
    return None


def batch_reentry(conn, job_id, failure):
    """Only a command bound to this exact failure permits another execution."""
    return row(conn, "SELECT 1 FROM execution_commands WHERE kind=? AND json_extract(result_json,'$.recovery_kind')='batch_member' "
        "AND json_extract(result_json,'$.recover_job_id')=? AND json_extract(result_json,'$.diagnostics.failure_id')=?",
        (KIND, job_id, failure.get('failure_id'))) is not None


def drain_batch_recovery(loop):
    """Re-enter the existing batch runner; successful siblings stay cached.

    The old Policy outcome remains immutable. A completion receipt records the
    continuation; ordinary Policy observes the newly published source work.
    """
    conn = loop.db.conn
    commands = rows(conn, "SELECT idempotency_key,result_json FROM execution_commands c WHERE kind=? AND execution_id=? "
                    "AND NOT EXISTS (SELECT 1 FROM execution_commands done WHERE done.idempotency_key='batch-recovery-completion:' || c.idempotency_key) "
                    "AND json_extract(result_json,'$.recovery_kind')='batch_member' ORDER BY rowid",
                    (KIND, loop.execution_id))
    for command in commands:
        receipt = json.loads(command['result_json'])
        key = 'batch-recovery-completion:' + command['idempotency_key']
        step = receipt['prior_failure']['step']; decision = json.loads(step['decision_json'])
        from .atom_evidence import continuation, run_batch
        from .actions import ResearchActions
        from ..execution.context import job_scope
        from ..experiments.bindings import effective_config
        execution = RuntimeService(conn).get_execution(loop.execution_id)
        valid = (execution['config_sha256'] == receipt['config_sha256'] and
                 digest(effective_config(conn,execution_id=loop.execution_id)) == receipt['effective_config_sha256'] and
                 digest(decision) == receipt['decision_sha256'] and
                 continuation(conn, step['action_job_id'], decision, json.loads(step['observation_json']), loop._research_snapshot()))
        for identity, expected in receipt['action_inputs'].items():
            saved = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (identity,))
            valid = valid and saved is not None and digest(json.loads(saved['payload'])) == expected
        _require(valid, 'technical_recovery_binding_changed', 'Original batch recovery bindings changed')
        with job_scope(loop.db, receipt['batch_job_id'], reference_existing=True):
            result = run_batch(ResearchActions(loop.dispatcher, loop.db), decision, receipt['batch_job_id'])
        with transaction(conn):
            RuntimeService(conn)._receipt(key, {'recovery_preview_id': receipt['preview_id']}, 'task_recovery_completion',
                loop.execution_id, {'source_step_id': step['step_id'], 'recover_job_id': receipt['recover_job_id'],
                                    'result': result, 'scientific_acceptance': False, 'reset_recovery_count': False})


def _closed_step_preview(conn, execution):
    """Recover a handoff after publication without replaying the completed step."""
    if execution['status'] != 'failed' or execution['desired_control'] != 'run' or not has_table(conn, 'policy_steps'):
        return None
    step = row(conn, 'SELECT s.* FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id '
        'WHERE r.execution_id=? ORDER BY s.step DESC LIMIT 1', (execution['execution_id'],))
    validated_handoff = bool(
        step
        and step['status'] in {'validated', 'audited'}
        and not step.get('action_job_id')
        and json.loads(step.get('decision_json') or '{}')
    )
    if not step or (step['status'] not in {'done', 'done_recovered'} and not validated_handoff):
        return None
    from .failure_recovery import stale_work
    obsolete = stale_work(conn, step['policy_run_id'])
    if not obsolete and (execution['config'].get('authorization_scope') != 'research_plan'
            or execution['config'].get('research_tree', {}).get('completion_target') not in {'plan_reviewed','plan_delivered'}):
        return None
    runtime = RuntimeService(conn)
    _require(current_context(conn) is None, 'technical_recovery_human_required', 'Apply recovery outside the worker')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'], 'runtime_owned', 'The previous owner must be released')
    _require(digest(execution['config']) == execution['config_sha256'], 'technical_recovery_binding', 'Frozen configuration identity differs')
    from .research_rounds import require_active_execution
    require_active_execution(conn, execution)
    _require(not row(conn, "SELECT 1 FROM jobs WHERE execution_id=? AND job_id<>? AND status IN ('running','queued','reserved') LIMIT 1",
                     (execution['execution_id'], execution['execution_id'])),
             'technical_recovery_action_started', 'Completed-step recovery requires all child work to be quiescent')
    branches = {}
    for pending in obsolete:
        for job in rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j JOIN b '
                'ON j.parent_job_id=b.job_id) SELECT j.* FROM jobs j JOIN b ON j.job_id=b.job_id', (pending['root_job_id'],)):
            branches[job['job_id']] = job
    _require(all(j['execution_id'] == execution['execution_id'] and j['status'] not in {'running','queued'} for j in branches.values()),
             'technical_recovery_action_started', 'Original obsolete work must be quiescent and retain its owner')
    from ..execution.retained_liabilities import unresolved, validated_operation_ids
    covered = validated_operation_ids(conn, execution['config'])
    # Existing stale-work cleanup may retire a verified unsent preparation;
    # a generic handoff has no such cleanup authority.
    _require(not unresolved(conn, covered=covered, include_not_sent=not bool(obsolete)),
             'technical_recovery_integrity', 'Reconcile uncertain original operations first')
    budgets = {'topic': runtime.budget(), 'execution': execution['budget']}
    _require(all(not b['blocked'] and b['available_microusd'] > 0 for b in budgets.values()),
             'technical_recovery_liability', 'Budget must permit the next original task')
    value = {'protocol': PROTOCOL, 'recovery_kind': 'stale_work' if obsolete else 'completed_step_handoff', 'execution_id': execution['execution_id'],
        'policy_run_id': step['policy_run_id'], 'step_id': step['step_id'], 'control_revision': execution['control_revision'],
        'config_sha256': execution['config_sha256'], 'completed_step_sha256': digest(step), 'obsolete_work': obsolete,
        'action_inputs': {key: digest(json.loads(j['payload'])) for key, j in branches.items()}, 'budgets': budgets,
        'prior_failure': {'step': step, 'jobs': [{k: j[k] for k in ('job_id','status','error','result','finished_at')}
            for j in branches.values()], 'root_job': row(conn, 'SELECT status,error,result,finished_at FROM jobs WHERE job_id=?',
                (execution['execution_id'],))},
        'next_action': 'supersede_stale_work_then_continue' if obsolete else 'observe_then_continue',
        'worker_started': False, 'next_control': 'resume',
        'applied_state': 'paused', 'reset_recovery_count': False}
    return {**value, 'preview_id': digest(value), 'applicable': True, 'blocking_reasons': []}


def _review_progress_continuation(conn, job_id, decision, before, after):
    """Only the original Review's progress may change its recovery snapshot."""
    target = decision.get('target_version')
    if decision.get('action') != 'review_version' or not target:
        return False
    def binding(view):
        research = view.get('research', {})
        artifacts = research.get('artifacts', [])
        return {**scientific_binding(view), 'research': {
            **{key: research.get(key) for key in
               ('topic_contract', 'current_selection', 'selection_revision', 'review_policy_version')},
            'artifacts': [{key: value for key, value in v.items()
                           if key != 'eligibility' or v['version_id'] != target} for v in artifacts]}}
    if binding(before) != binding(after):
        return False
    if not has_table(conn, 'research_review_bundles'):
        return False
    saved = rows(conn, 'WITH RECURSIVE branch(job_id) AS (SELECT ? UNION ALL '
        'SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) '
        'SELECT r.binding_json FROM research_review_bundles r JOIN branch b ON r.job_id=b.job_id '
        "WHERE json_extract(r.binding_json,'$.version_id')=?", (job_id, target))
    if len(saved) != 1:
        return False
    from ..research.service import ResearchService
    return json.loads(saved[0]['binding_json']) == ResearchService(conn).review_binding(target)


def _unclaimed_input_step(conn, execution):
    """A persisted request rejected before claim is not an uncertain send."""
    if execution['status'] != 'paused' or not (execution.get('error') or '').startswith('Scientific input is no longer current:'):
        return None
    step = row(conn, 'SELECT s.* FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id '
        'WHERE r.execution_id=? ORDER BY s.step DESC,s.attempt DESC LIMIT 1', (execution['execution_id'],))
    if not step or step['status'] not in {'paused','running'} or step['action'] != 'author_artifact':
        return None
    decision = json.loads(step['decision_json'])
    from .plan_completion import closing, current_chain, KINDS
    delivery = closing(conn)
    chain = current_chain(conn) if delivery else {}
    missing = next((kind for kind in KINDS if kind not in chain), None)
    closing_replan = (delivery and delivery['execution_id'] == execution['execution_id']
        and not decision.get('target_version') and decision.get('parent_versions')
        and decision.get('artifact_kind') in KINDS and missing in KINDS
        and KINDS.index(missing) < KINDS.index(decision['artifact_kind']))
    _require(closing_replan or decision.get('target_version') and decision.get('expected_head') == decision['target_version'],
             'technical_recovery_binding', 'Recover only the exact admitted revision target')
    branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j '
        'JOIN b ON j.parent_job_id=b.job_id) SELECT j.job_id FROM jobs j JOIN b ON j.job_id=b.job_id', (step['action_job_id'],))
    identities = {j['job_id'] for j in branch}
    operations = [o for o in rows(conn, 'SELECT operation_id,job_id FROM execution_operations') if o['job_id'] in identities]
    _require(bool(operations), 'technical_recovery_binding', 'No original prepared author request exists')
    for item in operations:
        op = OperationService(conn).get(item['operation_id'])
        call = row(conn, 'SELECT phase,attempt,cost_microusd,held_microusd FROM calls WHERE call_id=?', (item['operation_id'],))
        _require(not op['attempts'] and not op.get('raw') and call and call['phase'] == 'prepared'
                 and call['attempt'] == call['cost_microusd'] == call['held_microusd'] == 0,
                 'technical_recovery_integrity', 'An attempted or charged request cannot use zero-send recovery')
    from ..execution.retained_liabilities import unresolved
    _require(not unresolved(conn, covered=[o['operation_id'] for o in operations], include_not_sent=True),
             'technical_recovery_integrity', 'Resolve other pending operations before input recovery')
    return step, {'side_effects':'not_started', 'next_action':'resume_original_consumer',
        'remaining_model_rounds':None, 'code':'runtime_inputs_changed', 'message':execution['error'],
        'prepared_operation_ids':[o['operation_id'] for o in operations], 'replan_closing_chain':bool(closing_replan)}


def repaired_source_authorized(conn, execution_id):
    """Only an explicit native recovery receipt can adopt this repair source."""
    from ..version import source_version
    saved = row(conn, 'SELECT result_json FROM execution_commands WHERE kind=? AND execution_id=? '
        'ORDER BY rowid DESC LIMIT 1', (KIND, execution_id))
    receipt = json.loads(saved['result_json']) if saved else {}
    execution = RuntimeService(conn).get_execution(execution_id)
    return bool(execution and receipt.get('recovery_kind') in {'unclaimed_scientific_input','unclaimed_closing_chain'}
        and receipt.get('repair_source_version') == source_version()
        and receipt.get('config_sha256') == execution['config_sha256'])


def _task_failure_preview(conn, execution):
    """Re-enter an isolated original consumer after an explicit repair command.

    This grants no new correction slots or scientific vote. The original jobs,
    exact bindings, raw responses and cumulative budgets stay authoritative.
    """
    if execution['status'] not in {'failed', 'waiting', 'paused'} or execution['desired_control'] == 'stop' or not has_table(conn, 'policy_steps'):
        return None
    step = row(conn, "SELECT s.* FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id "
        "WHERE r.execution_id=? AND s.status='isolated' ORDER BY s.step DESC LIMIT 1", (execution['execution_id'],))
    unclaimed = _unclaimed_input_step(conn, execution) if not step else None
    if unclaimed:
        step, failure = unclaimed
        failed_job = step['action_job_id']
    else:
        if not step:
            return None
        from .failure_recovery import history
        failed_job = step.get('action_job_id') or step.get('audit_job_id') or step.get('decision_job_id')
        failures = [f for f in history(conn) if f['job_id'] == failed_job]
        if not failures:
            return None
        failure = failures[-1]
    _require(current_context(conn) is None, 'technical_recovery_human_required', 'Apply task recovery outside the worker')
    runtime = RuntimeService(conn); runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'], 'runtime_owned', 'The previous owner must be released')
    _require(failure['side_effects'] != 'unknown' and failure['next_action'] != 'pause_for_reconciliation',
             'technical_recovery_integrity', 'Reconcile uncertain side effects before task recovery')
    config = execution['config']; decision = json.loads(step['decision_json'])
    observation = json.loads(step['observation_json'])
    current = snapshot(conn, protocol=config.get('policy_protocol'), research_scope=config.get('research_scope'),
                       search_limits=config.get('search_limits'), execution_id=execution['execution_id'])
    from .atom_evidence import continuation
    same_inputs = scientific_binding(observation) == scientific_binding(current)
    if not same_inputs:
        same_inputs = _author_assessment_progress(conn, failed_job, decision, observation, current)
    if not same_inputs and decision.get('action') == 'seek_evidence':
        same_inputs = continuation(conn, failed_job, decision, observation, current)
    if not same_inputs:
        same_inputs = _review_progress_continuation(conn, failed_job, decision, observation, current)
    _require(same_inputs, 'technical_recovery_science_changed',
             'Task materials changed; replan under the current material instead of replaying the old consumer')
    _require(not row(conn, 'SELECT 1 FROM policy_science_outcomes WHERE step_id=?', (step['step_id'],)),
             'technical_recovery_published', 'A published outcome cannot be replaced')
    branch = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j JOIN b ON '
                  'j.parent_job_id=b.job_id) SELECT j.* FROM jobs j JOIN b ON j.job_id=b.job_id', (failed_job,))
    _require(branch and all(j['execution_id'] == execution['execution_id'] and j['status'] not in {'running','queued'} for j in branch),
             'technical_recovery_action_started', 'All original task descendants must be quiescent')
    if not failure.get('replan_closing_chain'):
        for job in branch:
            runtime.check_job_dependencies(job['job_id'])
    budgets = {'topic': runtime.budget(), 'execution': execution['budget']}
    _require(all(not b['blocked'] and b['available_microusd'] > 0 for b in budgets.values()),
             'technical_recovery_liability', 'Budget or unresolved delivery prevents task recovery')
    from ..experiments.bindings import effective_config
    value = {'protocol': PROTOCOL, 'recovery_kind': 'task_failure', 'execution_id': execution['execution_id'],
        'policy_run_id': step['policy_run_id'], 'step_id': step['step_id'], 'control_revision': execution['control_revision'],
        'config_sha256': execution['config_sha256'], 'effective_config_sha256': digest(effective_config(conn,execution_id=execution['execution_id'])),
        'decision_sha256': digest(decision), 'scientific_binding_sha256': digest(scientific_binding(current)),
        'action_inputs': {j['job_id']:digest(json.loads(j['payload'])) for j in branch},
        'budgets': budgets, 'remaining_corrections': failure['remaining_model_rounds'], 'diagnostics': failure,
        'prior_failure': {'step': step, 'jobs': [{k:j[k] for k in ('job_id','status','error','result','finished_at')} for j in branch]},
        'next_action':'resume_original_consumer_after_engineering_repair', 'worker_started':False,
        'next_control':'resume', 'applied_state':'paused', 'reset_recovery_count':False}
    if unclaimed:
        from ..version import source_version
        value.update(recovery_kind='unclaimed_closing_chain' if failure.get('replan_closing_chain') else 'unclaimed_scientific_input',
                     repair_source_version=source_version())
    return {**value, 'preview_id':digest(value), 'applicable':True, 'blocking_reasons':[]}


def _author_assessment_progress(conn, job_id, decision, before, after):
    """Append-only assessments do not change an already frozen author packet.

    They remain visible to subsequent Policy decisions. This only lets the old
    draft reach its original consumer and independent Review, not acceptance.
    """
    if decision.get('action') != 'author_artifact':
        return False
    old, current = scientific_binding(before), scientific_binding(after)
    original_assessments = old.pop('assessments')
    current_assessments = current.pop('assessments')
    if old != current or any(item not in current_assessments for item in original_assessments):
        return False
    additions = [item for item in current_assessments if item not in original_assessments]
    if not additions:
        return False
    for item in additions:
        job = row(conn, 'SELECT kind,status FROM jobs WHERE job_id=?', (item.get('job_id'),))
        if not job or job['status'] != 'done' or job['kind'] != 'policy_assess_evidence':
            return False
    # Only an already sent author, whose material cannot be rebuilt from the
    # newer assessment, may use this exception. All source/version bindings above
    # still have to match exactly.
    saved = rows(conn, 'WITH RECURSIVE b(job_id) AS (SELECT ? UNION ALL '
        'SELECT j.job_id FROM jobs j JOIN b ON j.parent_job_id=b.job_id) '
        'SELECT o.request_json FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id '
        'JOIN b ON b.job_id=o.job_id WHERE c.kind=?', (job_id, 'policy_author_' + decision.get('artifact_kind', '')))
    if len(saved) != 1:
        return False
    packet = json.loads(json.loads(saved[0]['request_json'])['user'])
    return not any(key in packet for key in ('assessments', 'evidence_assessments'))


@scoped_read
def preview(conn, execution_id, *, policy=None):
    try:
        if policy is not None:
            from .mainline_transition import preview as transition_preview
            from .search_obligations import CANDIDATE_PROTOCOL
            _require(policy == CANDIDATE_PROTOCOL, 'mainline_transition_invalid', 'Unknown mainline policy')
            return transition_preview(conn, execution_id)
        return _checked(conn, execution_id)
    except (FrameworkError, ValueError, TypeError, KeyError) as error:
        return {'protocol': PROTOCOL, 'execution_id': execution_id, 'applicable': False,
                'blocking_reasons': [{'code': getattr(error, 'code', 'technical_recovery_binding'), 'message': str(error)}]}


def apply(conn, execution_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user', policy=None):
    if policy is not None:
        from .mainline_transition import apply as transition_apply
        from .search_obligations import CANDIDATE_PROTOCOL
        _require(policy == CANDIDATE_PROTOCOL, 'mainline_transition_invalid', 'Unknown mainline policy')
        return transition_apply(conn, execution_id, expected_preview_id=expected_preview_id,
            expected_control_revision=expected_control_revision, idempotency_key=idempotency_key, reason=reason, actor=actor)
    _require(bool(reason.strip()) and bool(actor.strip()), 'technical_recovery_reason', 'Record an explicit human recovery reason')
    request = {'protocol': PROTOCOL, 'execution_id': execution_id, 'expected_preview_id': expected_preview_id,
               'expected_control_revision': expected_control_revision, 'reason': reason, 'actor': actor}
    runtime = RuntimeService(conn)
    with transaction(conn):
        old = runtime._command(idempotency_key, request)
        if old is not None:
            return old
        from ..execution.read_scope import read_scope
        # This complete preflight is read-only inside one uninterrupted write
        # transaction; cache pure scientific projections only until it ends.
        with read_scope(conn,stable_transaction=True):
            value = _checked(conn, execution_id)
        _require(value['control_revision'] == expected_control_revision and value['preview_id'] == expected_preview_id,
                 'conflict', 'Recovery preview changed; inspect a fresh preview')
        if value.get('recovery_kind') == 'terminal_route_continuation':
            successor = runtime.submit(value['command'], idempotency_key=idempotency_key + ':submit',
                source='cli', actor=actor, config=value['config'], budget_microusd=value['budget_microusd'])
            submission = runtime._command(idempotency_key + ':submit', {
                'command': value['command'], 'source': 'cli', 'actor': actor,
                'config': value['config'], 'budget_microusd': value['budget_microusd']})
            receipt = {**submission['research_route_continuation'], 'reason': reason, 'actor': actor,
                       'applicable': True, 'next_control': 'resume', 'worker_started': False}
            return runtime._receipt(idempotency_key, request, KIND, successor['execution_id'], receipt)
        revision = expected_control_revision + 1
        receipt = {**value, 'status': 'recovered_paused', 'control_revision': revision,
                   'original_control_revision': expected_control_revision, 'actor': actor, 'reason': reason}
        # The immutable command receipt preserves all prior operational failures.
        runtime._receipt(idempotency_key, request, KIND, execution_id, receipt)
        conn.execute("UPDATE execution_state SET desired_control='pause',control_revision=?,acknowledged_revision=? WHERE execution_id=?",
                     (revision, revision, execution_id))
        conn.execute("UPDATE jobs SET status='paused' WHERE job_id=?", (execution_id,))
        if value.get('recovery_kind') == 'unclaimed_closing_chain':
            conn.execute("UPDATE policy_steps SET status='stale' WHERE step_id=?", (value['step_id'],))
        elif value.get('recovery_kind') not in {'batch_member', 'stale_work', 'completed_step_handoff'}:
            conn.execute("UPDATE policy_steps SET status='technical_recovery_ready' WHERE step_id=?", (value['step_id'],))
        for job in value['prior_failure']['jobs']:
            if value.get('recovery_kind') not in {'task_preflight', 'batch_member', 'stale_work', 'completed_step_handoff'} and job['status'] not in {'done','partial'} and (value.get('recovery_kind')!='atom_source_acquisition' or job['status']=='failed'):
                conn.execute("UPDATE jobs SET status='blocked' WHERE job_id=?", (job['job_id'],))
        conn.execute('INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)',
                     (execution_id, revision, 'technical_recovery', reason, now()))
        runtime._event(KIND, execution_id, {'command_id': idempotency_key, 'preview_id': expected_preview_id, 'step_id': value['step_id']})
        return receipt


def continuing(conn, step, decision, view):
    """The receipt permits only its original decision under unchanged science."""
    if step.get('status') != 'technical_recovery_ready':
        return False
    _require(has_table(conn, 'execution_commands'), 'technical_recovery_binding_changed', 'Original recovery receipt is missing')
    found = row(conn, 'SELECT result_json FROM execution_commands WHERE kind=? AND execution_id='
                '(SELECT execution_id FROM policy_runs WHERE policy_run_id=?) ORDER BY rowid DESC LIMIT 1',
                (KIND, step['policy_run_id']))
    _require(found is not None, 'technical_recovery_binding_changed', 'Original recovery receipt is missing')
    receipt = json.loads(found['result_json'])
    from ..experiments.bindings import effective_config
    execution = RuntimeService(conn).get_execution(receipt['execution_id'])
    amendment = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                    ('task-preflight-selection:' + step['step_id'],))
    amended = json.loads(amendment['result_json']) if amendment else {}
    binding = task_binding(view, decision.model_dump(mode='json')) if receipt.get('recovery_kind') == 'task_preflight' else scientific_binding(view)
    decision_match = (
        receipt['decision_sha256'] == digest(decision.model_dump(mode='json'))
        or (amended.get('decision_sha256') == digest(decision.model_dump(mode='json')) and amended.get('preview_id') == receipt['preview_id'])
        or (receipt.get('diagnostics', {}).get('phase') == 'decision' and receipt['decision_sha256'] == digest({}))
    )
    valid = (receipt['step_id'] == step['step_id'] and decision_match
        and receipt['config_sha256'] == execution['config_sha256']
        and receipt['effective_config_sha256'] == digest(effective_config(conn, execution_id=execution['execution_id']))
        and receipt['scientific_binding_sha256'] == digest(binding))
    for identity, expected in receipt['action_inputs'].items():
        job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (identity,))
        valid = valid and job is not None and digest(json.loads(job['payload'])) == expected
    _require(valid, 'technical_recovery_binding_changed', 'Recovered decision bindings changed; do not purchase a replacement decision')
    return True


def revalidate_selection(loop, step, observation):
    """Use the paid original selection and its remaining slots, never a new vote."""
    if step.get('status') != 'technical_recovery_ready':
        return None
    conn = loop.db.conn
    saved = row(conn, 'SELECT result_json FROM execution_commands WHERE kind=? AND execution_id=? ORDER BY rowid DESC LIMIT 1',
                (KIND, loop.execution_id))
    receipt = json.loads(saved['result_json']) if saved else {}
    if receipt.get('step_id') != step['step_id'] or receipt.get('recovery_kind') != 'task_preflight':
        return None
    from .models import PolicyDecision
    from ..execution.context import job_scope
    old = PolicyDecision.model_validate(json.loads(step['decision_json']))
    continuing(conn, step, old, loop._research_snapshot())
    key = 'task-preflight-selection:' + step['step_id']
    amended = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?', (key,))
    if amended:
        value = json.loads(amended['result_json'])
        return PolicyDecision.model_validate(value['decision'])
    job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (step['decision_job_id'],))
    frozen = json.loads(job['payload'])
    with job_scope(loop.db, step['decision_job_id'], reference_existing=True):
        selection = loop.policy_model.select([o.model_dump(mode='json') for o in offers_from_view(frozen['observation'])],
            frozen['observation'], repair_error=frozen.get('repair_error'), job_id=step['decision_job_id'])
    selection = selection.model_dump(mode='json')
    decision = offer_to_decision(json.loads(step['offer_json']), selection)
    proof = consumed_output_receipt(conn, receipt['policy_operation_id'], job_id=step['decision_job_id'])
    _require(proof['result'] == selection, 'technical_recovery_binding', 'Revalidated selection must consume its exact paid response')
    value = {'preview_id': receipt['preview_id'], 'policy_operation_id': receipt['policy_operation_id'],
        'correction_receipt_id': proof['correction_receipt_id'], 'selection': selection,
        'decision': decision.model_dump(mode='json'), 'decision_sha256': digest(decision.model_dump(mode='json')),
        'original_action_job_id': step['action_job_id']}
    with transaction(conn):
        RuntimeService(conn)._receipt(key, value, 'task_preflight_selection', loop.execution_id, value)
        loop._update_step(step['step_id'], selection_json=canonical(selection), decision_json=canonical(value['decision']),
                          action_job_id=None)
    step.update(selection_json=canonical(selection), decision_json=canonical(value['decision']), action_job_id=None)
    return decision
