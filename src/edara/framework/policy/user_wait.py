"""Read and resume the original answered research request; never grant budget."""
import json

from ..domain.contracts import FrameworkError
from ..execution.store import has_table, row, rows


def _execution_id(conn, request):
    # Questions also exist before bootstrap/R2. An answer may supply their
    # missing scope, but cannot create an execution or initialize runtime schema.
    if not request.get('job_id') or not has_table(conn, 'execution_state'):
        return None
    job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (request['job_id'],))
    return (job or {}).get('execution_id')


def requests(conn, execution_id=None):
    if not has_table(conn, 'policy_science_requests'):
        return []
    result = []
    for saved in rows(conn, 'SELECT * FROM policy_science_requests ORDER BY rowid'):
        value = json.loads(saved['data_json'])
        identity = _execution_id(conn, value)
        if execution_id and identity != execution_id:
            continue
        answer = row(conn, 'SELECT data_json FROM policy_science_responses WHERE request_id=?', (saved['request_id'],))
        result.append({**value, 'request_id':saved['request_id'], 'execution_id':identity,
                       'answered':bool(answer), 'response':json.loads(answer['data_json']) if answer else None})
    return result


def require_answerable(conn, request):
    from ..execution.service import RuntimeService
    from . import research_rounds
    identity = _execution_id(conn, request)
    if identity:
        execution = RuntimeService(conn).get_execution(identity)
        if execution and (execution['desired_control'] == 'stop' or execution['status'] in {'stopped','completed','failed'}):
            raise FrameworkError('request_sealed', 'A stopped or sealed execution cannot be revived by an answer')
    if request.get('round_id') != research_rounds.active_id(conn):
        raise FrameworkError('request_stale', 'The request belongs to a historical round')


def resume_answered(conn, execution):
    from ..execution.service import RuntimeService
    from .science import PolicyScienceService
    if execution['status'] != 'waiting' or execution['desired_control'] != 'run':
        return None
    if (execution.get('result') or {}).get('status') not in {'needs_user_decision','needs_resources'}:
        return None
    waiting = requests(conn, execution['execution_id'])
    if not waiting or any(not q['answered'] for q in waiting):
        return None
    latest = waiting[-1]
    require_answerable(conn, latest)
    mandate = PolicyScienceService(conn).mandate() or {}
    if latest['response'].get('mandate_version') != mandate.get('mandate_version'):
        return None
    if execution['budget']['unknown_hold_microusd'] or execution['budget']['blocked']:
        return None
    return RuntimeService(conn).control(execution['execution_id'], 'resume',
        expected_control_revision=execution['control_revision'],
        idempotency_key='research-answer-resume:'+latest['response']['response_id'],
        reason='Continue the original run after its exact current research answer; no new budget')
