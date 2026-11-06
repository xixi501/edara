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


def delivery_requests(conn, execution_id):
    """Only explicitly receipted successor answers can carry delivery authority."""
    direct = requests(conn, execution_id)
    if direct:
        return direct
    from ..execution.service import RuntimeService
    from .route_continuation import validate_retention
    execution = RuntimeService(conn).get_execution(execution_id)
    config = (execution or {}).get('config', {})
    marker = config.get('research_route_continuation') or {}
    identities = (marker.get('scientific_revision') or {}).get('response_ids', [])
    if not identities:
        return []
    receipt = validate_retention(conn, config)
    if receipt.get('successor_execution_id') != execution_id:
        return []
    prior = delivery_requests(conn, receipt['predecessor_execution_id'])
    if any(not q['answered'] for q in prior):
        return []
    return [q for q in prior if q['response']['response_id'] in identities]


def delivery_mandate_matches(conn, answer):
    """Native stage binding changes retain scope; arbitrary mandate edits do not."""
    from .science import PolicyScienceService
    current = PolicyScienceService(conn).mandate() or {}
    identity = current.get('mandate_version')
    expected = answer.get('mandate_version')
    seen = set()
    while identity and identity not in seen:
        if identity == expected:
            return True
        seen.add(identity)
        saved = row(conn, 'SELECT previous_version,data_json FROM policy_science_mandates WHERE mandate_version=?', (identity,))
        body = json.loads(saved['data_json']) if saved else {}
        handoff = body.get('program_handoff') or {}
        if (not saved or body.get('topic_contract_version') != current.get('topic_contract_version')
                or handoff.get('previous_mandate_version') != saved['previous_version']):
            return False
        command = row(conn, 'SELECT result_json FROM policy_science_commands WHERE idempotency_key=?',
                      (handoff.get('command_idempotency_key'),))
        receipt = json.loads(command['result_json']) if command else {}
        if (receipt.get('mandate_version') != identity or receipt.get('previous_mandate_version') != saved['previous_version']
                or receipt.get('topic_contract_version') != current.get('topic_contract_version')):
            return False
        identity = saved['previous_version']
    return False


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
    from ..execution.model_recovery import dispatch_blockers
    if execution['budget']['blocked'] or dispatch_blockers(conn, execution['execution_id']):
        return None
    return RuntimeService(conn).control(execution['execution_id'], 'resume',
        expected_control_revision=execution['control_revision'],
        idempotency_key='research-answer-resume:'+latest['response']['response_id'],
        reason='Continue the original run after its exact current research answer; no new budget')
