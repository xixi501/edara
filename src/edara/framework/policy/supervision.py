"""Run liveness checks over native records, separate from scientific judgment."""
from .program_schedule import next_program_obligation

PROTOCOL = 'bounded-design/v1'


def enabled(view):
    return (view.get('mandate', {}).get('idea_portfolio') or {}).get('supervision_protocol') == PROTOCOL


def mandatory_failure(view):
    """Material acquisition cannot repair an isolated required Review contract."""
    if not enabled(view):
        return None
    obligation = next_program_obligation(view)
    active = set((view.get('research_tree') or {}).get('active_version_ids', []))
    for failure in view.get('task_failures', []):
        task = failure['task']
        if failure.get('category') not in {'engineering', 'output_contract', 'authorization', 'integrity'}:
            continue
        if failure.get('next_action') not in {'isolate_and_replan', 'pause_for_reconciliation', 'request_configuration'}:
            continue
        targets = set(task['targets'])
        required = (obligation and task['action'] == obligation['action']
                    and (not obligation.get('target') or obligation['target'] in targets))
        required = required or (task['action'] == 'review_version' and bool(targets & active))
        if required:
            return {'code': 'mandatory_action_unavailable', 'failure_id': failure['failure_id'],
                    'task': task, 'scientific_acceptance': False}
    return None
