"""Reviewed Plan -> preparation, through existing R2 receipts and DFS history.

The completed run stays completed. This is a change of authorized stage, not
engineering recovery, a new research round, or a grant of experimental calls.
"""
from __future__ import annotations

import json
import time

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row, transaction
from ..execution.read_scope import scoped_read

FIELD = 'reviewed_preparation_handoff'
KIND = 'reviewed_preparation_handoff'
PROTOCOL = 'reviewed-preparation-handoff/v1'
FIELDS = {'protocol', 'predecessor_execution_id', 'predecessor_config_sha256',
          'expected_control_revision', 'mandate_version', 'plan_version_id'}


def require(condition, message):
    if not condition:
        raise FrameworkError('preparation_handoff_invalid', message)


def latest(conn, round_id):
    if not has_table(conn, 'execution_commands'):
        return None
    saved = row(conn, "SELECT result_json FROM execution_commands WHERE kind=? "
                "AND json_extract(result_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1", (KIND, round_id))
    return json.loads(saved['result_json']) if saved else None


def _execution(conn, identity):
    if not identity or not has_table(conn, 'execution_state') or not has_table(conn, 'jobs'):
        return None
    value = row(conn, 'SELECT s.execution_id,s.source,s.config_json,s.config_sha256,s.desired_control,s.owner_epoch,j.status,j.payload FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?', (identity,))
    if value:
        value['config'] = json.loads(value['config_json'])
        value['command'] = json.loads(value['payload'])
        if digest(value['config']) != value['config_sha256']:
            raise FrameworkError('retained_billing_authorization_invalid', 'The frozen execution configuration hash is invalid')
    return value


def parent_binding(conn, config):
    """Immutable carryover proof; never cache live scientific eligibility here."""
    LIABILITIES = 'retained_billing_liabilities'
    marker = config.get(FIELD)
    require(isinstance(marker, dict) and set(marker) == FIELDS and marker.get('protocol') == PROTOCOL,
            'An exact reviewed-Plan handoff binding is required')
    require(config.get('authorization_scope') in {'preparation', 'research_preparation'},
            'This handoff authorizes preparation only')
    parent = _execution(conn, marker['predecessor_execution_id'])
    require(parent and parent['command'].get('kind') == 'policy' and parent['status'] == 'completed'
            and parent['config_sha256'] == marker['predecessor_config_sha256']
            and digest(parent['config']) == parent['config_sha256']
            and parent['config'].get('authorization_scope') == 'research_plan'
            and parent['config'].get('research_tree', {}).get('completion_target') == 'plan_reviewed',
            'Retain the exact completed Plan execution and frozen configuration')
    for key in (LIABILITIES, 'round_id', 'mode', 'evidence_search_policy', 'research_scope',
                'processing_policy', 'source_selection_policy'):
        require(config.get(key) == parent['config'].get(key), 'Preserve the predecessor binding: ' + key)
    return parent


@scoped_read
def validate_submission(conn, command, config, *, source=None, budget_microusd=None):
    from ..execution.service import RuntimeService
    from . import research_rounds, research_tree
    from .science import PolicyScienceService
    parent = parent_binding(conn, config)
    marker = config[FIELD]
    require(source is None or source in {'human', 'cli'}, 'Use an explicit human or CLI stage handoff')
    require(config.get('round_id') == research_rounds.active_id(conn), 'Retain the active scientific round')
    if command.get('kind') == 'policy':
        require(config.get('authorization_scope') == 'research_preparation' and research_tree.validate_config(config),
                'Policy preparation requires its explicit preparation_ready route')
    else:
        request = command.get('request') or {}
        require(command.get('kind') == 'experiment' and config.get('authorization_scope') == 'preparation'
                and request.get('action') in {'prepare_resources', 'implement_experiment', 'verify_implementation'}
                and request.get('plan_version_id') == marker['plan_version_id'],
                'Direct preparation must bind the exact Plan and preparation action')
    saved = latest(conn, config.get('round_id'))
    if saved:
        require(saved['marker'] == marker, 'A stage handoff cannot be retargeted')
        require(saved['route_handoff'] == (command.get('kind') == 'policy'),
                'The receipted preparation route cannot change command kind')
        if source is not None and command.get('kind') == 'policy':
            require(config.get('engineering_predecessor_execution_id'),
                    'Reuse the original successor; another Policy needs ordinary engineering recovery')
        return saved
    require(not any(config.get(k) for k in ('engineering_predecessor_execution_id', 'mainline_transition',
                                           'source_selection_transition', 'unstarted_execution_replacement')),
            'A completed stage handoff is not an engineering continuation')
    runtime = RuntimeService(conn)
    actual = runtime.get_execution(parent['execution_id'])
    delivered = row(conn, 'SELECT status FROM policy_runs WHERE execution_id=? ORDER BY rowid DESC LIMIT 1',
                    (parent['execution_id'],)) if has_table(conn, 'policy_runs') else None
    require(delivered and delivered['status'] == 'plan_reviewed' and not actual['inflight']
            and type(marker['expected_control_revision']) is int
            and actual['control_revision'] == marker['expected_control_revision'],
            'The predecessor must have delivered a Plan, drained work and unchanged control')
    from ..execution.context import current_context
    require(current_context(conn) is None, 'A worker cannot grant its own new research stage')
    runtime.assert_quiescent()
    owner = row(conn, 'SELECT owner_id,expires_at FROM execution_owner WHERE singleton=1')
    require(not owner or not owner['owner_id'] or (owner['expires_at'] or 0) <= time.time(),
            'Release the previous worker lease before stage handoff')
    require(not row(conn, "SELECT 1 FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' AND e.desired_control='run' "
        "AND json_extract(e.config_json,'$.round_id') IS ? "
        "AND j.status IN ('queued','running','draining','waiting','paused') LIMIT 1", (config.get('round_id'),)),
        'Another Policy still owns dispatch authority')
    science = PolicyScienceService(conn)
    mandate = science._mandate(marker['mandate_version'])
    authority = mandate.get('authorization') or {}
    authorization = _execution(conn, authority.get('execution_id'))
    require(authority.get('scope') == 'preparation' and authority.get('source') == 'human'
            and authorization and authorization['command'].get('kind') == 'experiment_authorize'
            and authorization['source'] == 'human' and authorization['status'] == 'completed'
            and mandate.get('preparation_plan_version_id') == marker['plan_version_id']
            and 'execute_experiment' not in mandate.get('allowed_actions', []),
            'A completed human preparation authorization must bind this Plan')
    plan = science.research.get_version(marker['plan_version_id'])
    require(plan and plan['kind'] == 'experiment_plan' and not science.research._version_issues(plan)
            and science.research.eligibility(plan['version_id'])['qualification'] == 'eligible',
            'Recheck the Plan, its independent review and current dependencies')
    if command.get('kind') == 'policy':
        cursor = research_tree.current_cursor(conn) if research_tree.enabled(conn) else {}
        require(cursor.get('status') == 'plan_reviewed' and cursor.get('final_version_id') == plan['version_id'],
                'Policy handoff continues the exact delivered route')
    budget = runtime.budget()
    require(budget['initialized'] and not budget['blocked'] and budget['available_microusd'] is not None
            and (budget_microusd is None or 0 < budget_microusd <= budget['available_microusd']),
            'Preparation retains the Topic budget and every outstanding hold')
    return {'protocol': PROTOCOL, 'round_id': config.get('round_id'), 'marker': marker,
            'predecessor_execution_id': parent['execution_id'], 'plan_version_id': plan['version_id'],
            'route_handoff': command.get('kind') == 'policy'}


@scoped_read
def preview(conn, predecessor_execution_id, preparation_config, *, budget_microusd=None):
    """Read-only preview after the ordinary human preparation authorization."""
    from copy import deepcopy
    from ..execution.operations import OperationService
    from ..execution.service import RuntimeService
    from .science import PolicyScienceService
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(predecessor_execution_id)
    require(parent is not None, 'Select the completed Policy execution')
    mandate = PolicyScienceService(conn).mandate() or {}
    marker = {'protocol': PROTOCOL, 'predecessor_execution_id': predecessor_execution_id,
              'predecessor_config_sha256': parent['config_sha256'],
              'expected_control_revision': parent['control_revision'], 'mandate_version': mandate.get('mandate_version'),
              'plan_version_id': mandate.get('preparation_plan_version_id')}
    config = deepcopy(preparation_config)
    config.update({FIELD: marker, 'authorization_scope': 'research_preparation',
                   'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'}})
    command = {**parent['command'], 'policy_run_id': 'policy-' + digest([marker, config])[:16]}
    budget = runtime.budget()['available_microusd'] if budget_microusd is None else budget_microusd
    proof = validate_submission(conn, command, config, source='human', budget_microusd=budget)
    liability = config.get('retained_billing_liabilities')
    covered = {
        op.get('operation_id')
        for op in (liability.get('operations') or () if isinstance(liability, dict) else ())
        if isinstance(op, dict) and op.get('operation_id')
    }
    blocking = OperationService.unresolved_operations(conn, covered=covered, include_not_sent=True)
    topic_budget = runtime.budget()
    if (
        topic_budget['blocked']
        or (liability is not None and topic_budget['available_microusd'] is None)
        or (topic_budget['available_microusd'] is not None and topic_budget['available_microusd'] < 0)
    ):
        blocking.append({'code': 'budget_unavailable'})
    require(not blocking, canonical(blocking))
    body = {**proof, 'config': config, 'command': command, 'budget_microusd': budget,
            'topic_budget': runtime.budget(), 'model_calls_required': 0, 'budget_granted': False,
            'holds_released': False, 'execution_authorized': False, 'applicable': True}
    return {**body, 'preview_id': digest(body)}


def apply(conn, proposed, *, idempotency_key):
    from ..execution.service import RuntimeService
    body = {k: v for k, v in proposed.items() if k != 'preview_id'}
    require(digest(body) == proposed.get('preview_id'), 'The preview changed')
    with transaction(conn):
        return RuntimeService(conn).submit(proposed['command'], idempotency_key=idempotency_key,
            config=proposed['config'], budget_microusd=proposed['budget_microusd'], source='human')


def record(runtime, proof, successor_id, *, idempotency_key):
    saved = latest(runtime.conn, proof['round_id'])
    if saved:
        return saved
    successor = runtime.get_execution(successor_id)
    result = {**proof, 'successor_execution_id': successor_id,
              'successor_config_sha256': successor['config_sha256'],
              'route_config': {**successor['config'].get('research_tree', {}),
                  'authorization_scope': successor['config']['authorization_scope'], 'execution_id': successor_id}}
    if proof['route_handoff']:
        from .science import PolicyScienceService
        science = PolicyScienceService(runtime.conn)
        mandate = science._mandate(proof['marker']['mandate_version'])
        body = {k: v for k, v in mandate.items()
                if k not in {'mandate_version', 'version_id', 'previous_version', 'created_at'}}
        body.update(authorization_scope='research_preparation', research_tree=successor['config']['research_tree'],
                    stage_handoff={'protocol': PROTOCOL, 'execution_id': successor_id,
                                   'previous_mandate_version': mandate['mandate_version']})
        adopted = science._save_mandate(body, mandate['mandate_version'])
        result['adopted_mandate_version'] = adopted['mandate_version']
    receipt = runtime._receipt('preparation-handoff:' + idempotency_key, proof, KIND, successor_id, result)
    if proof['route_handoff']:
        from .research_tree import begin_preparation
        begin_preparation(runtime.conn, receipt)
    return receipt
