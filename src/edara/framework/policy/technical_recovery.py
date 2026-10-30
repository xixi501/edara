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


def _checked(conn, execution_id):
    runtime = RuntimeService(conn)
    execution = runtime.get_execution(execution_id)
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
    current = snapshot(conn, protocol=config.get('policy_protocol'))
    binding = scientific_binding(observation)
    if source_recovery:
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
             'step': {k: step[k] for k in ('step_id','status','error','result_json')},
             'jobs': [{k: j[k] for k in ('job_id','status','error','result','finished_at')} for j in branch]}
    value = {'protocol': PROTOCOL, 'execution_id': execution_id, 'policy_run_id': run['policy_run_id'],
        'step_id': step['step_id'], 'control_revision': execution['control_revision'],
        'config_sha256': execution['config_sha256'], 'effective_config_sha256': digest(effective),
        'decision_sha256': digest(decision), 'scientific_binding_sha256': digest(scientific_binding(current) if source_recovery else binding),
        **({'recovery_kind':'atom_source_acquisition'} if source_recovery else {}),
        'policy_operation_id': operation['operation_id'], 'request_hash': operation['request_hash'],
        'raw_id': operation['raw']['raw_id'], 'raw_hash': operation['raw']['raw_hash'],
        'action_inputs': {j['job_id']: digest(json.loads(j['payload'])) for j in branch},
        'budgets': budget, 'prior_failure': prior,
        'projection_change': {'old_run_requirements': observation.get('run_requirements', {}).get('completed'),
                              'current_run_requirements': current.get('run_requirements', {}).get('completed'),
                              'scientific_content_changed': False},
        'worker_started': False, 'next_control': 'resume', 'applied_state': 'paused'}
    return {**value, 'preview_id': digest(value), 'applicable': True, 'blocking_reasons': []}


@scoped_read
def preview(conn, execution_id):
    try:
        return _checked(conn, execution_id)
    except (FrameworkError, ValueError, TypeError, KeyError) as error:
        return {'protocol': PROTOCOL, 'execution_id': execution_id, 'applicable': False,
                'blocking_reasons': [{'code': getattr(error, 'code', 'technical_recovery_binding'), 'message': str(error)}]}


def apply(conn, execution_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user'):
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
        revision = expected_control_revision + 1
        receipt = {**value, 'status': 'recovered_paused', 'control_revision': revision,
                   'original_control_revision': expected_control_revision, 'actor': actor, 'reason': reason}
        # The immutable command receipt preserves all prior operational failures.
        runtime._receipt(idempotency_key, request, KIND, execution_id, receipt)
        conn.execute("UPDATE execution_state SET desired_control='pause',control_revision=?,acknowledged_revision=? WHERE execution_id=?",
                     (revision, revision, execution_id))
        conn.execute("UPDATE jobs SET status='paused' WHERE job_id=?", (execution_id,))
        conn.execute("UPDATE policy_steps SET status='technical_recovery_ready' WHERE step_id=?", (value['step_id'],))
        for job in value['prior_failure']['jobs']:
            if value.get('recovery_kind')!='atom_source_acquisition' or job['status']=='failed':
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
    valid = (receipt['step_id'] == step['step_id'] and receipt['decision_sha256'] == digest(decision.model_dump(mode='json'))
        and receipt['config_sha256'] == execution['config_sha256']
        and receipt['effective_config_sha256'] == digest(effective_config(conn, execution_id=execution['execution_id']))
        and receipt['scientific_binding_sha256'] == digest(scientific_binding(view)))
    for identity, expected in receipt['action_inputs'].items():
        job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (identity,))
        valid = valid and job is not None and digest(json.loads(job['payload'])) == expected
    _require(valid, 'technical_recovery_binding_changed', 'Recovered decision bindings changed; do not purchase a replacement decision')
    return True
