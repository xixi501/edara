"""Explicit R2 successor for a terminal run with a provable route defect.

The original scientific conclusion remains historical. Only the new execution
may repair the active path and request the still-missing independent Review.
"""
from __future__ import annotations

import json
import time

from ..domain.contracts import FrameworkError
from ..execution.context import current_context
from ..execution.read_scope import scoped_read
from ..execution.store import digest, row, rows
from . import research_rounds, research_tree

PROTOCOL = 'research-route-continuation/v1'
FIELD = 'research_route_continuation'
KIND = 'research_route_continuation'


def _require(condition, message):
    if not condition:
        raise FrameworkError('research_route_continuation_invalid', message)


@scoped_read
def preview(conn, execution_id):
    from ..execution.service import RuntimeService
    from .science import PolicyScienceService
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(execution_id)
    if parent and parent['status'] == 'stopped':
        return _stopped_preview(conn, parent, runtime)
    _require(current_context(conn) is None, 'A worker cannot authorize its own terminal continuation')
    _require(parent and parent['command'].get('kind') == 'policy' and parent['status'] == 'completed'
             and (parent.get('result') or {}).get('status') == 'inconclusive',
             'Only a completed inconclusive Policy run can use route continuation')
    _require(digest(parent['config']) == parent['config_sha256'], 'The predecessor configuration changed')
    _require(parent['config'].get('authorization_scope') == research_tree.PLAN_SCOPE,
             'This continuation retains research only through independent Plan review')
    rid = research_rounds.active_id(conn)
    _require(parent['config'].get('round_id') == rid == research_rounds.scope_id(conn),
             'The original scientific round must still be active')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id,expires_at FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'] or (owner['expires_at'] or 0) <= time.time(),
             'Release the existing worker lease before continuation')
    research_tree._no_pending(conn)
    others = rows(conn, "SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' AND json_extract(e.config_json,'$.round_id') IS ? "
        "AND j.status IN ('queued','running','draining','paused','waiting') AND e.desired_control='run'", (rid,))
    _require(not others, 'Another Policy execution still has dispatch authority')
    run_id = parent['command'].get('policy_run_id')
    run = row(conn, 'SELECT * FROM policy_runs WHERE policy_run_id=? AND execution_id=?', (run_id, execution_id))
    step = row(conn, 'SELECT * FROM policy_steps WHERE policy_run_id=? ORDER BY step DESC LIMIT 1', (run_id,))
    _require(run and run['status'] == 'inconclusive' and step and step['action'] == 'conclude'
             and step['status'] in {'done', 'done_recovered'}, 'Retain the original completed conclusion and step')
    result = json.loads(step['result_json'])
    conclusion = row(conn, 'SELECT data_json FROM policy_science_conclusions WHERE conclusion_id=?',
                     (result.get('conclusion_id'),))
    _require(result.get('status') == 'inconclusive' and conclusion
             and json.loads(conclusion['data_json']).get('status') == 'inconclusive',
             'The terminal step must reference its original scientific conclusion')
    state = research_tree.view(conn)
    repair = state.get('pending_repair')
    _require(repair and research_tree.configuration(conn)['execution_id'] == execution_id,
             'A current exact dependency repair is required; scientific exhaustion cannot be reopened here')
    budget = runtime.budget()
    remaining = min(parent['budget']['available_microusd'] or 0, budget['available_microusd'] or 0)
    _require(not budget['blocked'] and not parent['budget']['blocked'] and remaining > 0,
             'Continuation requires remaining original funds')
    facts = {'protocol': PROTOCOL, 'execution_id': execution_id, 'round_id': rid,
        'control_revision': parent['control_revision'], 'predecessor_config_sha256': parent['config_sha256'],
        'predecessor_command_sha256': digest(parent['command']), 'terminal_step_id': step['step_id'],
        'terminal_result_sha256': digest(result), 'conclusion_id': result['conclusion_id'],
        'conclusion_sha256': digest(conclusion['data_json']), 'pending_repair': repair,
        'mandate_version': (PolicyScienceService(conn).mandate() or {}).get('mandate_version'),
        'topic_budget': budget, 'parent_budget': parent['budget']}
    marker = {'protocol': PROTOCOL, 'predecessor_execution_id': execution_id,
              'binding_sha256': digest(facts), 'expected_control_revision': parent['control_revision']}
    config = {**parent['config'], FIELD: marker, 'engineering_predecessor_execution_id': execution_id}
    command = {**parent['command'], 'policy_run_id': 'policy-' + digest(marker)[:16]}
    value = {**facts, 'config': config, 'command': command, 'budget_microusd': remaining,
        'recovery_kind': 'terminal_route_continuation', 'applicable': True, 'model_calls_required': 0,
        'old_terminal_preserved': True, 'holds_released': False, 'budget_granted': False,
        'scientific_acceptance': False, 'worker_started': False, 'next_control': 'resume',
        'applied_state': 'new_successor_paused'}
    return {**value, 'preview_id': digest(value)}


def _stopped_preview(conn, parent, runtime):
    """An explicit command may continue repaired engineering work after a stop.

    Keep the old execution terminal; bind a paused successor to the current
    science and exact old failures instead of editing their historical states.
    """
    from .failure_recovery import history, resolved
    from .research_observation import scientific_binding, snapshot
    from ..execution.retained_liabilities import unresolved
    from ..version import source_version
    eid = parent['execution_id']; config = parent['config']
    _require(current_context(conn) is None, 'A worker cannot authorize its own stopped continuation')
    _require(parent['command'].get('kind') == 'policy' and parent['desired_control'] == 'stop'
             and parent['acknowledged_revision'] == parent['control_revision'], 'Retain the acknowledged original stop')
    _require(digest(config) == parent['config_sha256'] and config.get('authorization_scope') == research_tree.PLAN_SCOPE,
             'Retain the frozen Plan-only authority')
    rid = research_rounds.active_id(conn)
    _require(config.get('round_id') == rid == research_rounds.scope_id(conn), 'Retain the original active round')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'], 'Release the previous worker before continuation')
    _require(not unresolved(conn, include_not_sent=True), 'Reconcile original operations before continuation')
    active = rows(conn, "SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' AND json_extract(e.config_json,'$.round_id') IS ? "
        "AND j.status IN ('queued','running','draining','paused','waiting')", (rid,))
    _require(not active, 'Another Policy execution already owns this round')
    _require(not row(conn, "SELECT 1 FROM jobs WHERE execution_id=? AND status IN ('running','queued')", (eid,)),
             'All original jobs must be quiescent')
    run = row(conn, 'SELECT * FROM policy_runs WHERE execution_id=? ORDER BY rowid DESC LIMIT 1', (eid,))
    _require(run is not None, 'The original Policy run is required')
    failures = [f for f in history(conn) if f.get('category') == 'engineering' and f.get('side_effects') == 'recorded'
                and f.get('next_action') == 'isolate_and_replan' and not resolved(conn, f)
                and row(conn, 'SELECT 1 FROM jobs WHERE job_id=? AND execution_id=?', (f['job_id'], eid))]
    _require(failures, 'A recorded unresolved engineering failure is required; scientific stops are not reopened')
    _require(research_tree.configuration(conn)['execution_id'] == eid, 'Continue only the current original route owner')
    budget = runtime.budget(); remaining = min(budget['available_microusd'] or 0, parent['budget']['available_microusd'] or 0)
    _require(not budget['blocked'] and not parent['budget']['blocked'] and remaining > 0, 'Retain remaining original funds')
    view = snapshot(conn, protocol=config.get('policy_protocol'), research_scope=config.get('research_scope'),
                    search_limits=config.get('search_limits'), execution_id=eid)
    repair = {'kind': 'engineering_stop', 'failure_ids': [f['failure_id'] for f in failures],
              'source_version': source_version(), 'scientific_binding_sha256': digest(scientific_binding(view))}
    facts = {'protocol': PROTOCOL, 'execution_id': eid, 'round_id': rid,
        'control_revision': parent['control_revision'], 'predecessor_config_sha256': parent['config_sha256'],
        'predecessor_command_sha256': digest(parent['command']), 'original_run_sha256': digest(run),
        'original_failures': failures, 'pending_repair': repair, 'topic_budget': budget, 'parent_budget': parent['budget']}
    marker = {'protocol': PROTOCOL, 'predecessor_execution_id': eid, 'binding_sha256': digest(facts),
              'expected_control_revision': parent['control_revision'], 'engineering_repair': repair}
    successor_config = {**config, FIELD: marker, 'engineering_predecessor_execution_id': eid}
    command = {**parent['command'], 'policy_run_id': 'policy-' + digest(marker)[:16]}
    value = {**facts, 'config': successor_config, 'command': command, 'budget_microusd': remaining,
        'recovery_kind': 'terminal_route_continuation', 'applicable': True, 'model_calls_required': 0,
        'old_terminal_preserved': True, 'holds_released': False, 'budget_granted': False,
        'scientific_acceptance': False, 'worker_started': False, 'next_control': 'resume',
        'applied_state': 'new_successor_paused'}
    return {**value, 'preview_id': digest(value)}


def repaired_failure_ids(conn):
    """Only a receipted successor can replan the named engineering failures."""
    from ..execution.retained_liabilities import active_config
    from ..version import source_version
    config = active_config(conn)
    if (config.get(FIELD) or {}).get('scientific_revision'):
        if current_context(conn) is not None:
            receipt = validate_retention(conn, config)
            from .technical_recovery import repaired_source_authorized
            _require(receipt['pending_repair']['source_version'] == source_version()
                     or repaired_source_authorized(conn, current_context(conn)['execution_id']),
                     'Resume using the exact frozen scientific-continuation source')
        return set()  # A scientific amendment never clears engineering failures.
    repair = (config.get(FIELD) or {}).get('engineering_repair')
    if not repair:
        return set()
    validate_retention(conn, config)
    if repair['source_version'] != source_version() and current_context(conn) is None:
        # Inspection under newer repair code grants no old failure exemption.
        # A stopped run can still be diagnosed and explicitly continued into a
        # newly frozen successor. An active worker must match its exact source.
        return set()
    _require(repair['source_version'] == source_version(), 'Resume using the exact frozen repair source')
    return set(repair['failure_ids'])


@scoped_read
def preview_scientific(conn, execution_id, *, changes, response_ids):
    """Bind human answers and newly adopted science to a stopped, funded route.

    Reuse R2 submission and the existing route receipt. This is neither an
    engineering exemption nor permission to resample an unchanged review.
    """
    from ..execution.service import RuntimeService
    from ..execution.retained_liabilities import unresolved
    from ..research.service import ResearchService
    from ..research.rubrics import active as active_rubrics
    from ..version import source_version
    from .guidance import validate_version
    from .science import PolicyScienceService
    _require(current_context(conn) is None, 'A worker cannot authorize its own scientific continuation')
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(execution_id)
    _require(parent and parent['command'].get('kind') == 'policy' and
             (parent['status'] == 'failed' or parent['status'] == 'stopped'
              and parent['desired_control'] == 'stop' and parent['control_revision'] == parent['acknowledged_revision']),
             'Stop and drain the predecessor before changing scientific configuration')
    rid = research_rounds.active_id(conn)
    _require(rid and rid == parent['config'].get('round_id') == research_rounds.scope_id(conn),
             'Retain the original active scientific round')
    _require(parent['config'].get('authorization_scope') == research_tree.PLAN_SCOPE,
             'Retain research only through independent Plan review')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id,expires_at FROM execution_owner WHERE singleton=1')
    _require(not owner or not owner['owner_id'] or (owner['expires_at'] or 0) <= time.time(),
             'Release the previous coordinator before continuation')
    _require(not unresolved(conn, include_not_sent=True), 'Reconcile unresolved operations before scientific continuation')
    previous = row(conn, "SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' AND json_extract(e.config_json,'$.round_id')=? ORDER BY j.rowid DESC LIMIT 1", (rid,))
    _require(previous and previous['execution_id'] == execution_id, 'Continue only the latest Policy owner of this round')
    allowed = {'source_revision','policy_guidance_version','rubric_policy','benchmark_input_guidance_version'}
    _require(isinstance(changes, dict) and bool(changes) and not set(changes)-allowed,
             'Only explicitly versioned source, guidance and adopted rubric fields may change')
    _require(any(parent['config'].get(k) != v for k,v in changes.items()), 'An unchanged configuration is not a new scientific phase')
    from .plan_completion import closing, RESERVE_POLICY
    reserve_closeout = closing(conn)
    reserve_authorized = bool(parent['status'] == 'failed' and parent['config'].get('plan_closeout_policy') == RESERVE_POLICY
        and parent['config'].get('final_plan_review_required') is True
        and reserve_closeout and reserve_closeout.get('trigger') == 'budget_reserve'
        and reserve_closeout.get('execution_id') == execution_id
        and set(changes) == {'source_revision'})
    _require(isinstance(response_ids, list) and (bool(response_ids) or reserve_authorized) and len(set(response_ids)) == len(response_ids),
             'Bind the recorded human answers supporting this continuation')
    answers = []
    for identity in sorted(response_ids):
        saved = row(conn, 'SELECT data_json FROM policy_science_responses WHERE response_id=?', (identity,))
        answer = json.loads(saved['data_json']) if saved else None
        _require(answer and answer.get('round_id') == rid, 'A recorded answer must belong to this scientific round')
        answers.append(answer)
    contract = ResearchService(conn).current_contract()
    mandate = PolicyScienceService(conn).mandate()
    _require(contract and mandate and mandate['topic_contract_version'] == contract['version_id'],
             'Explicitly authorize the current contract before continuation')
    from .user_wait import delivery_requests, delivery_mandate_matches
    current_answers = {q['response']['response_id'] for q in delivery_requests(conn, execution_id)
                       if q['answered'] and delivery_mandate_matches(conn, q['response'])
                       and isinstance(q['response'].get('answer'), dict)
                       and q['response']['answer'].get('resolution') == 'deliver_current'}
    delivery_authorized = (parent['config'].get('research_tree', {}).get('completion_target') == 'plan_delivered'
                           and bool(current_answers & set(response_ids)))
    _require(parent['status'] != 'failed' or (delivery_authorized or reserve_authorized) and set(changes) == {'source_revision'},
             'A failed owner may only acquire an explicitly requested delivery successor after source repair')
    from .plan_completion import deferred_reviews
    deferred = deferred_reviews(conn, execution_id) if delivery_authorized else []
    research_tree._no_pending(conn, retained_review_jobs={j['job_id'] for d in deferred for j in d['jobs']})
    rubric = active_rubrics(conn)
    config = {k:v for k,v in parent['config'].items() if k not in {
        FIELD,'engineering_predecessor_execution_id','scientific_predecessor_execution_id',
        'source_selection_transition','unstarted_execution_replacement','mainline_transition'}}
    config.update(changes)
    validate_version(config.get('policy_guidance_version'))
    _require(rubric and config.get('rubric_policy') == rubric['protocol'], 'Freeze the explicitly adopted rubric policy')
    _require(config.get('benchmark_input_guidance_version') in (None,'public-supplement/v1','public-supplement/v2'),
             'Retain an explicit supported input clarification')
    budget = runtime.budget()
    remaining = min(budget['available_microusd'] or 0, parent['budget']['available_microusd'] or 0)
    _require(not budget['blocked'] and not parent['budget']['blocked'] and remaining > 0, 'Retain only remaining original funds')
    revision = {'protocol':'scientific-route-revision/v1','changes':changes,'response_ids':sorted(response_ids),
        **({'reserve_closeout_sha256':digest(reserve_closeout)} if reserve_authorized else {})}
    facts = {'protocol':PROTOCOL,'execution_id':execution_id,'round_id':rid,
        'control_revision':parent['control_revision'],'predecessor_config_sha256':parent['config_sha256'],
        'contract_version':contract['version_id'],'mandate_version':mandate['mandate_version'],
        'rubric_policy':rubric,'answers':answers,'source_version':source_version(),'deferred_reviews':deferred,
        'topic_budget':budget,'parent_budget':parent['budget'],'revision':revision}
    marker = {'protocol':PROTOCOL,'predecessor_execution_id':execution_id,
        'binding_sha256':digest(facts),'expected_control_revision':parent['control_revision'],
        'scientific_revision':revision}
    config.update({FIELD:marker,'scientific_predecessor_execution_id':execution_id})
    command = {**parent['command'],'policy_run_id':'policy-'+digest(marker)[:16]}
    value = {**facts,'config':config,'command':command,'budget_microusd':remaining,
        'pending_repair':{'kind':'authorized_scientific_revision','contract_version':contract['version_id'],
                          'rubric_policy':rubric,'source_version':facts['source_version']},
        'model_calls_required':0,'applicable':True,'old_terminal_preserved':True,
        'holds_released':False,'budget_granted':False,'scientific_acceptance':False,'worker_started':False}
    return {**value,'preview_id':digest(value)}


def _marker_preview(conn, marker):
    revision = marker.get('scientific_revision')
    if revision:
        _require(revision.get('protocol') == 'scientific-route-revision/v1', 'Unknown scientific continuation protocol')
        return preview_scientific(conn, marker.get('predecessor_execution_id'),
            changes=revision.get('changes'), response_ids=revision.get('response_ids'))
    return preview(conn, marker.get('predecessor_execution_id'))


def validate_submission(conn, command, config, *, source=None, budget_microusd=None):
    marker = config.get(FIELD) or {}
    _require(marker.get('protocol') == PROTOCOL, 'Bind the exact route continuation protocol')
    _require(source is None or source in {'human', 'cli'}, 'Terminal continuation requires explicit human authorization')
    proposed = _marker_preview(conn, marker)
    _require(command == proposed['command'] and config == proposed['config'],
             'Only the previewed successor identity may change; preserve scope, models and recovery limits')
    _require(budget_microusd is None or budget_microusd == proposed['budget_microusd'],
             'Allocate only the unspent original allowance')
    return proposed


def validate_retention(conn, config):
    """After submission, use its immutable receipt rather than the old preview."""
    marker = config.get(FIELD) or {}
    saved = row(conn, "SELECT result_json FROM execution_commands WHERE kind='submit' "
        "AND json_extract(result_json,'$.research_route_continuation.marker.binding_sha256')=?",
        (marker.get('binding_sha256'),))
    if saved:
        from ..execution.service import RuntimeService
        result = json.loads(saved['result_json'])['research_route_continuation']
        successor = RuntimeService(conn).get_execution(result['successor_execution_id'])
        _require(result['marker'] == marker and successor and successor['config'] == config,
                 'Retain the exact receipted successor configuration')
        return result
    proposed = _marker_preview(conn, marker)
    _require(config == proposed['config'], 'Retain the exact previewed successor configuration')
    return proposed


def record(runtime, proposed, successor_id, *, idempotency_key):
    successor = runtime.get_execution(successor_id)
    runtime.control(successor_id, 'pause', expected_control_revision=successor['control_revision'],
                    idempotency_key=idempotency_key + ':pause', reason='Authorized route continuation awaits explicit resume')
    result = {'protocol': PROTOCOL, 'predecessor_execution_id': proposed['execution_id'],
        'successor_execution_id': successor_id, 'successor_policy_run_id': proposed['command']['policy_run_id'],
        'preview_id': proposed['preview_id'], 'marker': proposed['config'][FIELD],
        'budget_microusd': proposed['budget_microusd'], 'old_terminal_preserved': True,
        'pending_repair': proposed['pending_repair'], 'scientific_acceptance': False,
        'status': 'paused', 'control_revision': runtime.get_execution(successor_id)['control_revision']}
    runtime._event(KIND, successor_id, result)
    return result
