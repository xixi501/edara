"""Opt-in durable validation pauses, resumed only through native control."""
from ..execution.store import digest, transaction, row
from ..execution.service import RuntimeControlError

PROTOCOL = 'research-validation/v1'
PHASES = ('startup_audited', 'first_idea_reviewed', 'first_method_authored', 'final_plan_reviewed')


def validate(config):
    policy = config.get('validation_checkpoints')
    if policy is None:
        return
    if (not isinstance(policy, dict) or set(policy) != {'protocol', 'phases'} or policy['protocol'] != PROTOCOL
            or not isinstance(policy['phases'], (list, tuple)) or not policy['phases']
            or len(set(policy['phases'])) != len(policy['phases']) or not set(policy['phases']) <= set(PHASES)):
        raise RuntimeControlError('execution_config_invalid', 'Invalid frozen validation checkpoints')


def ready(view, phases):
    research = view.get('research') or {}
    contract = research.get('topic_contract') or {}
    artifacts = research.get('artifacts', [])
    result = []
    if 'startup_audited' in phases and contract.get('version_id'):
        result.append(('startup_audited', contract['version_id']))
    if 'first_idea_reviewed' in phases and (view.get('idea_portfolio') or {}).get('comparison_performed'):
        reviewed = [v['version_id'] for v in artifacts if v['kind'] == 'idea'
                    and v.get('eligibility', {}).get('review_completed')]
        if reviewed:
            result.append(('first_idea_reviewed', sorted(reviewed)[0]))
    if 'first_method_authored' in phases and (view.get('idea_portfolio') or {}).get('selected_candidate_valid'):
        methods = [v['version_id'] for v in artifacts if v['kind'] == 'method']
        if methods:
            result.append(('first_method_authored', sorted(methods)[0]))
    for version in artifacts:
        if ('final_plan_reviewed' in phases and version['kind'] == 'experiment_plan'
                and version.get('eligibility', {}).get('review_completed')):
            result.append(('final_plan_reviewed', version['version_id']))
    return result


def enforce(loop, view):
    validate(loop.config)
    policy = loop.config.get('validation_checkpoints')
    if not policy:
        return
    for phase, binding in ready(view, policy['phases']):
        runtime = loop.runtime
        if phase in {'first_idea_reviewed', 'first_method_authored'}:
            import json
            previous = row(loop.db.conn, "SELECT result_json FROM execution_commands WHERE kind='validation_checkpoint' "
                "AND execution_id=? AND json_extract(result_json,'$.phase')=? ORDER BY rowid LIMIT 1",
                (loop.execution_id, phase))
            if previous:
                binding = json.loads(previous['result_json'])['binding']
        identity = 'validation-checkpoint:' + digest([loop.execution_id, phase, binding])
        request = {'protocol': PROTOCOL, 'execution_id': loop.execution_id, 'phase': phase, 'binding': binding}
        with transaction(loop.db.conn):
            receipt = runtime._command(identity, request)
            execution = runtime.get_execution(loop.execution_id)
            if receipt:
                if execution['desired_control'] == 'run' and execution['control_revision'] > receipt['pause_revision']:
                    continue  # An explicit native resume; not an automatic scientific approval.
            else:
                control = runtime.control(loop.execution_id, 'pause',
                    expected_control_revision=execution['control_revision'], idempotency_key=identity + ':pause',
                    reason='Validation checkpoint requires inspection: ' + phase)
                receipt = runtime._receipt(identity, request, 'validation_checkpoint', loop.execution_id,
                    {**request, 'pause_revision': control['control_revision'], 'scientific_acceptance': False})
        raise RuntimeControlError('runtime_paused', 'Validation checkpoint: ' + phase, diagnostics=receipt)
