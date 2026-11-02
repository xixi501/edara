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


def validate_submission(conn, command, config, *, source=None, budget_microusd=None):
    marker = config.get(FIELD) or {}
    _require(marker.get('protocol') == PROTOCOL, 'Bind the exact route continuation protocol')
    _require(source is None or source in {'human', 'cli'}, 'Terminal continuation requires explicit human authorization')
    proposed = preview(conn, marker.get('predecessor_execution_id'))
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
    proposed = preview(conn, marker.get('predecessor_execution_id'))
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
