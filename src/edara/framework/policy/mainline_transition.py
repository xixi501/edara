"""Explicit same-round policy adoption through existing R2 command receipts."""
from __future__ import annotations

import json
import time

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row, rows, transaction
from ..execution.read_scope import scoped_read
from .search_obligations import CANDIDATE_PROTOCOL

PROTOCOL = 'mainline-policy-transition/v1'
KIND = 'mainline_policy_transition'


def latest(conn, round_id):
    if not round_id or not has_table(conn, 'execution_commands'):
        return None
    saved = row(conn, "SELECT result_json FROM execution_commands WHERE kind=? "
                "AND json_extract(result_json,'$.round_id')=? ORDER BY rowid DESC LIMIT 1", (KIND, round_id))
    return json.loads(saved['result_json']) if saved else None


def _require(condition, message):
    if not condition:
        raise FrameworkError('mainline_transition_invalid', message)


@scoped_read
def preview(conn, execution_id):
    from ..execution.service import RuntimeService
    from ..execution.retained_liabilities import validated_operation_ids, unresolved
    from . import research_rounds, research_scope
    from .science import PolicyScienceService
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(execution_id)
    _require(parent and parent['command'].get('kind') == 'policy', 'Select an existing Policy execution')
    rid = parent['config'].get('round_id')
    _require(rid and rid == research_rounds.active_id(conn), 'Retain the exact active scientific round')
    _require(not latest(conn, rid), 'This round already has its policy transition receipt')
    _require(parent['status'] == 'paused' and parent['desired_control'] == 'pause'
             and parent['acknowledged_revision'] == parent['control_revision'] and not parent['inflight'],
             'Pause and drain the predecessor before changing the mainline policy')
    owner = row(conn, 'SELECT * FROM execution_owner WHERE singleton=1') if has_table(conn, 'execution_owner') else None
    _require(not owner or not owner.get('owner_id') or (owner.get('expires_at') or 0) <= time.time(),
             'Release the Topic coordinator lease before policy adoption')
    others = rows(conn, "SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(e.config_json,'$.round_id')=? AND json_extract(j.payload,'$.kind')='policy' "
        "AND e.desired_control='run' AND j.status IN ('queued','running','waiting','draining')", (rid,))
    _require(not others, 'Another execution still has dispatch authority')
    _require(not row(conn, "SELECT 1 FROM research_versions WHERE json_extract(provenance_json,'$.round_id')=?", (rid,)),
             'Adopt this entry policy before the round publishes its first scientific candidate')
    _require(not unresolved(conn, covered=validated_operation_ids(conn, parent['config']), include_not_sent=False),
             'Reconcile unrelated uncertain operations before policy adoption')
    mandate = PolicyScienceService(conn).mandate()
    _require(mandate and mandate.get('round_id') == rid and mandate.get('authorization_scope') == 'research_plan',
             'The frozen round must authorize research through independent Plan review')
    budget = runtime.budget()
    _require(not budget['blocked'] and budget['available_microusd'] is not None, 'Topic accounting must be intact')
    jobs = rows(conn, "SELECT job_id,kind,status,input_sha256,result FROM jobs WHERE execution_id=? ORDER BY job_id", (execution_id,))
    jobs = [{**{k: v for k, v in item.items() if k != 'result'}, 'result_sha256': digest(item['result'])} for item in jobs]
    from ..execution.operations import OperationService
    from ..execution.correction import _history
    from .failure_recovery import correction_allowance
    last_step = row(conn, 'SELECT decision_job_id FROM policy_steps WHERE policy_run_id=? ORDER BY step DESC LIMIT 1',
                    (parent['command'].get('policy_run_id'),)) if has_table(conn, 'policy_steps') else None
    paid = []
    for saved in rows(conn, 'SELECT o.operation_id,c.kind,j.status FROM execution_operations o '
            'JOIN calls c ON c.call_id=o.operation_id JOIN jobs j ON j.job_id=o.job_id '
            'WHERE o.execution_id=? ORDER BY o.created_at', (execution_id,)) if has_table(conn, 'execution_operations') else []:
        operation = OperationService(conn).get(saved['operation_id'])
        remaining = (min(correction_allowance(conn, operation), max(0, 2-len(_history(conn, operation['operation_id']))))
                     if saved['status'] != 'done' or operation['job_id'] == (last_step or {}).get('decision_job_id') else None)
        paid.append({**saved, 'job_id': operation['job_id'], 'request_hash': operation['request_hash'],
            'raw_id': (operation.get('raw') or {}).get('raw_id'),
            'remaining_corrections': remaining,
            'next_action': ('published' if saved['status'] == 'done' else 'consume_locally'
                if operation.get('raw') and saved['kind'] in {'atomize', 'atom_evidence_sections'}
                else 'retain_original_recovery')})
    from .failure_recovery import history
    failures = [f for f in history(conn) if f.get('round_id') == rid]
    records = rows(conn, "SELECT record_id,kind,status,packet_sha256 FROM policy_topic_core_records WHERE round_id=? ORDER BY rowid", (rid,)) if has_table(conn, 'policy_topic_core_records') else []
    scope = research_scope.for_policy(parent['config'].get('research_scope'), CANDIDATE_PROTOCOL)
    facts = {'protocol': PROTOCOL, 'policy': CANDIDATE_PROTOCOL, 'round_id': rid,
        'predecessor_execution_id': execution_id, 'predecessor_config_sha256': parent['config_sha256'],
        'predecessor_command_sha256': digest(parent['command']), 'control_revision': parent['control_revision'],
        'previous_mandate_version': mandate['mandate_version'], 'topic_contract_version': mandate['topic_contract_version'],
        'topic_budget': budget, 'parent_budget': parent['budget'], 'jobs_sha256': digest(jobs),
        'recorded_core_work': records, 'task_failures': failures,
        'paid_consumers': paid,
        'search_usage': research_scope.stage_usage(conn, round_id=rid),
        'pending_jobs': [j for j in jobs if j['status'] not in {'done', 'failed', 'cancelled', 'stale'}]}
    marker = {'protocol': PROTOCOL, 'predecessor_execution_id': execution_id,
              'binding_sha256': digest(facts), 'expected_control_revision': parent['control_revision']}
    config = {k: v for k, v in parent['config'].items() if k not in {
        'source_selection_transition', 'unstarted_execution_replacement', 'mainline_transition'}}
    config.update(evidence_search_policy=CANDIDATE_PROTOCOL, research_scope=scope,
                  mainline_transition=marker, engineering_predecessor_execution_id=execution_id)
    command = {**parent['command'], 'policy_run_id': 'policy-' + digest(marker)[:16]}
    # A successor receives only the predecessor's unspent allowance. Topic costs
    # and unknown holds already remain charged in their original ledger scopes.
    remaining = max(0, min(parent['budget']['available_microusd'], budget['available_microusd']))
    body = {**facts, 'config': config, 'command': command, 'budget_microusd': remaining,
        'model_calls_required': 0, 'applicable': True, 'holds_released': False,
        'budget_granted': False, 'scientific_acceptance': False, 'resume_required': True,
        'changes': ['draft_before_targeted_exploration', 'candidate_dependency_review',
                    'no_global_core_prerequisite', 'no_fixed_four_query_minimum'],
        'paid_work_policy': 'Reuse captured responses and completed members; do not dispatch unstarted global exploration.'}
    return {**body, 'preview_id': digest(body)}


def validate_submission(conn, command, config):
    marker = config.get('mainline_transition') or {}
    _require(marker.get('protocol') == PROTOCOL, 'The successor needs its explicit transition binding')
    saved = latest(conn, config.get('round_id'))
    if saved:
        _require(marker == saved['marker'] and config.get('evidence_search_policy') == saved['policy'],
                 'Continuation must retain the original policy adoption')
        return saved
    proposed = preview(conn, marker.get('predecessor_execution_id'))
    _require(command == proposed['command'] and config == proposed['config'],
             'Only the previewed same-round policy and its effective scope may change')
    return proposed


def record(runtime, proposed, successor_id, *, idempotency_key):
    from .science import PolicyScienceService
    previous = latest(runtime.conn, proposed['round_id'])
    if previous:
        return previous
    science = PolicyScienceService(runtime.conn)
    mandate = science.mandate()
    _require(mandate['mandate_version'] == proposed['previous_mandate_version'], 'The mandate changed')
    key = 'mainline-transition:' + idempotency_key
    binding = {'protocol': PROTOCOL, 'command_idempotency_key': key,
               'previous_mandate_version': mandate['mandate_version'], 'preview_id': proposed['preview_id']}
    body = {k: v for k, v in mandate.items() if k not in {'mandate_version', 'version_id', 'created_at', 'previous_version'}}
    body.update(evidence_search_policy=CANDIDATE_PROTOCOL, mainline_transition=binding)
    adopted = science._save_mandate(body, mandate['mandate_version'])
    successor = runtime.get_execution(successor_id)
    runtime.control(successor_id, 'pause', expected_control_revision=successor['control_revision'],
                    idempotency_key=key + ':pause', reason='Policy adopted; explicit resume remains required')
    result = {**binding, 'round_id': proposed['round_id'], 'policy': CANDIDATE_PROTOCOL,
        'mandate_version': adopted['mandate_version'], 'successor_execution_id': successor_id,
        'predecessor_execution_id': proposed['predecessor_execution_id'],
        'marker': proposed['config']['mainline_transition'], 'topic_contract_version': proposed['topic_contract_version'],
        'topic_budget': proposed['topic_budget'], 'inherited_failures': proposed['task_failures'],
        'paid_consumers': proposed['paid_consumers'],
        'parked_job_ids': [j['job_id'] for j in proposed['pending_jobs']],
        'holds_released': False, 'budget_granted': False, 'scientific_acceptance': False}
    return runtime._receipt(key, binding, KIND, successor_id, result)


def apply(conn, execution_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user'):
    from ..execution.service import RuntimeService
    runtime = RuntimeService(conn)
    request = {'execution_id': execution_id, 'expected_preview_id': expected_preview_id,
        'expected_control_revision': expected_control_revision, 'reason': reason}
    with transaction(conn):
        previous = runtime._command(idempotency_key, request)
        if previous:
            return previous
        proposed = preview(conn, execution_id)
        _require(proposed['preview_id'] == expected_preview_id and proposed['control_revision'] == expected_control_revision,
                 'Inspect a fresh preview; the original control or material binding changed')
        _require(isinstance(reason, str) and bool(reason.strip()), 'Record the explicit policy adoption reason')
        successor = runtime.submit(proposed['command'], idempotency_key=idempotency_key + ':submit',
            source='cli', actor=actor, config=proposed['config'], budget_microusd=proposed['budget_microusd'])
        result = {**latest(conn, proposed['round_id']), 'status': successor['status'], 'applicable': True}
        return runtime._receipt(idempotency_key, request, 'mainline_transition_apply', successor['execution_id'], result)


def consume_captured_sources(db, config):
    """Finish compatible paid source consumers on explicit successor resume.

    Uses the original Atomizer, source-fidelity checks and R2 continuations. The
    captured client has no provider/send path; unstarted exploration stays parked.
    """
    if not config.get('mainline_transition'):
        return []
    from ..execution.context import job_scope, require_job
    from ..execution.operations import OperationService
    from ..execution.output import CapturedOutputClient
    from ..p1a.agents import Atomizer, RuleReviewer, TargetSectionSelection
    from .entrypoints import start_job, finish_job, raise_if_control
    adopted = latest(db.conn, config.get('round_id'))
    _require(adopted and adopted['marker'] == config['mainline_transition'], 'Original adoption receipt is required')
    results, reviewed_papers = [], set()
    for item in adopted.get('paid_consumers', []):
        if item['next_action'] != 'consume_locally':
            continue
        original = OperationService(db.conn).get(item['operation_id'])
        _require(original and original['request_hash'] == item['request_hash']
                 and (original.get('raw') or {}).get('raw_id') == item['raw_id'], 'Captured source binding changed')
        old_job = row(db.conn, 'SELECT * FROM jobs WHERE job_id=?', (item['job_id'],))
        payload = json.loads(old_job['payload'])
        job = start_job(db, kind=item['kind'], phase='p1a', paper_id=old_job['paper_id'],
                        payload={**payload, 'captured_operation_id': item['operation_id']}, reuse_terminal=True)
        saved = row(db.conn, 'SELECT status,result FROM jobs WHERE job_id=?', (job,))
        if saved['status'] == 'done':
            results.append(json.loads(saved['result']))
            if item['kind'] == 'atomize':
                reviewed_papers.add(old_job['paper_id'])
            continue
        with job_scope(db, job):
            try:
                client = CapturedOutputClient(db, item['operation_id'])
                if item['kind'] == 'atomize':
                    section = db.fetchone('SELECT * FROM sections WHERE section_id=?', (payload['section_id'],))
                    _require(section and section['text_sha256'] == payload['text_sha256'], 'Source section changed')
                    value = Atomizer(db, client).run(old_job['paper_id'], section, job,
                                                     evidence_target=payload.get('evidence_target'))
                else:
                    # Run the same selection schema against its original frozen
                    # packet; section extraction is never dispatched here.
                    request = original['request']
                    frozen = json.loads(request['user'])
                    sections = [dict(s) for s in db.fetchall('SELECT section_id,title,text,text_sha256 FROM sections '
                        'WHERE paper_id=? ORDER BY ordinal', (old_job['paper_id'],))]
                    _require(sections == frozen['sections'], 'Selection source sections changed')
                    from .atom_evidence import validate_target
                    validate_target(db.conn, payload['evidence_target'])
                    selected = TargetSectionSelection.model_validate(client.complete_json(
                        request['system'], request['user'], job_id=job, kind=item['kind']))
                    value = {**selected.model_dump(mode='json'), 'evidence_target': payload['evidence_target']}
                require_job(db.conn, job, publish=True)
                value = {**value, 'reused_from': item['job_id'], 'operation_id': item['operation_id'],
                         'raw_id': item['raw_id'], 'scientific_acceptance': False}
                finish_job(db, job, result=value)
                results.append(value)
                if item['kind'] == 'atomize':
                    reviewed_papers.add(old_job['paper_id'])
            except Exception as error:
                raise_if_control(error)
                from .failure_recovery import capture
                from .research_observation import snapshot
                from ..execution.service import RuntimeControlError
                failure = capture(db.conn, {'action': 'admit_evidence', 'target': old_job['paper_id']},
                    snapshot(db.conn, include_action_menu=False, include_search_audit=False), error,
                    job_id=job, phase='local_consumer')
                finish_job(db, job, status='failed', error=error, result={**failure,
                           'original_operation_id': item['operation_id'], 'new_model_calls': 0})
                if failure['next_action'] == 'pause_for_reconciliation':
                    raise RuntimeControlError('runtime_reconciliation_required', str(error)) from error
    # Same boundary order as AdmissionRunner: commit extraction, then run the
    # local fidelity consumer. A crash between them resumes only this check.
    for paper_id in sorted(reviewed_papers):
        job = start_job(db, kind='review', phase='p1a', paper_id=paper_id,
            payload={'purpose': 'captured_source_fidelity', 'adoption': adopted['preview_id']}, reuse_terminal=True)
        if row(db.conn, 'SELECT status FROM jobs WHERE job_id=?', (job,))['status'] == 'done':
            continue
        with job_scope(db, job):
            value = RuleReviewer(db).run(paper_id)
            finish_job(db, job, result=value)
    return results


def parked_job(conn, job_id):
    """A frozen, drained predecessor has no continuing dispatch authority.

    This releases only the global scheduling dependency. Its unfinished sources
    and scientific limitations stay in the candidate packet; money stays held.
    """
    from . import research_rounds
    from ..execution.service import RuntimeService
    adopted = latest(conn, research_rounds.scope_id(conn))
    if not adopted or job_id not in adopted.get('parked_job_ids', []):
        return False
    job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))
    if not job or job['execution_id'] != adopted['predecessor_execution_id']:
        return False
    parent = RuntimeService(conn).get_execution(job['execution_id'])
    return bool(parent and parent['status'] == 'paused' and parent['desired_control'] == 'pause'
                and parent['acknowledged_revision'] == parent['control_revision'] and not parent['inflight'])
