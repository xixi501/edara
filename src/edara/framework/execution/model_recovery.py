"""Bounded pure-model transport recovery over the existing R2 attempt ledger.

Adapted from the retired model_recovery_adapter: closure is not proof of zero
remote work or zero cost. Unknown liabilities stay in the original budgets.
"""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import timezone
from email.utils import parsedate_to_datetime
import json
import math
import random
import time

from ..domain.contracts import FrameworkError
from .store import canonical, digest, has_table, now, row, rows, transaction

PROTOCOL = 'model-transport-recovery/v1'
AUTHORITY = 'execution-model-recovery/v1'
DEFAULT_MODEL = {'protocol': PROTOCOL, 'enabled': True, 'max_attempts': 4,
                 'backoff_seconds': [10, 30, 90], 'jitter_fraction': 0.2,
                 'http_statuses': [408, 409, 429, 500, 502, 503, 504, 529],
                 'retry_closed_unknown': True}
DEFAULT_REVIEW = {'enabled': True, 'max_rounds': 2}
NETWORK_ERRORS = {'ReadTimeout', 'WriteTimeout', 'ReadError', 'WriteError',
                  'RemoteProtocolError', 'ConnectError', 'ConnectTimeout'}
PERMANENT_CODES = {'insufficient_quota', 'quota_exceeded', 'billing_hard_limit_reached',
                   'credit_balance_too_low', 'authentication_error', 'invalid_api_key',
                   'invalid_request_error', 'context_length_exceeded', 'context_window_exceeded',
                   'model_context_window_exceeded'}


def validate_policy(policy):
    if not isinstance(policy, dict) or type(policy.get('enabled', False)) is not bool:
        raise FrameworkError('invalid_recovery_policy', 'Recovery requires an explicit boolean enabled flag')
    if policy.get('protocol') == PROTOCOL:
        if (set(policy) != set(DEFAULT_MODEL) or type(policy['retry_closed_unknown']) is not bool
                or type(policy['max_attempts']) is not int or not 1 <= policy['max_attempts'] <= 4
                or not isinstance(policy['http_statuses'], list)
                or any(type(s) is not int or s not in DEFAULT_MODEL['http_statuses'] for s in policy['http_statuses'])
                or type(policy['jitter_fraction']) not in (int, float) or not 0 <= policy['jitter_fraction'] <= .2):
            raise FrameworkError('invalid_recovery_policy', 'Use bounded, versioned pure-model recovery')
    elif policy.get('protocol') is not None:
        raise FrameworkError('invalid_recovery_policy', 'Unknown recovery protocol')
    if policy.get('enabled'):
        maximum = 4 if policy.get('protocol') == PROTOCOL else 3
        delays = policy.get('backoff_seconds')
        if (type(policy.get('max_attempts')) is not int or not 1 <= policy['max_attempts'] <= maximum
                or not isinstance(delays, list) or len(delays) != policy['max_attempts'] - 1
                or any(type(d) not in (int, float) or not math.isfinite(d) or not 0 <= d <= 300 for d in delays)):
            raise FrameworkError('invalid_recovery_policy', 'Recovery must have finite frozen attempt and delay limits')
    return deepcopy(policy)


def authorization(conn, execution_id):
    if not has_table(conn, 'execution_commands'):
        return None
    saved = row(conn, 'SELECT result_json FROM execution_commands WHERE execution_id=? AND kind=? ORDER BY rowid DESC LIMIT 1',
                (execution_id, AUTHORITY))
    if not saved:
        return None
    value = json.loads(saved['result_json'])
    execution = row(conn, 'SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?', (execution_id,))
    if not execution or digest(json.loads(execution['config_json'])) != value['config_sha256'] or execution['config_sha256'] != value['config_sha256']:
        raise FrameworkError('recovery_authority_changed', 'Original frozen execution differs from its recovery authorization')
    validate_policy(value['policy']['model_transport'])
    return value


def execution_policy(conn, execution_id, config=None):
    saved = authorization(conn, execution_id)
    if saved:
        return deepcopy(saved['policy'])
    if config is None:
        source = row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (execution_id,))
        config = json.loads(source['config_json']) if source else {}
    return deepcopy(config.get('recovery_policy') or {})


def operation_policy(conn, operation):
    policy = operation['recovery_policy']
    if operation['profile'].get('effect_type'):
        return {}  # Model authority must never widen an external effect.
    saved = authorization(conn, operation['execution_id'])
    if saved and operation['operation_id'] in saved['operation_bindings']:
        bound = saved['operation_bindings'][operation['operation_id']]
        if bound['request_hash'] != operation['request_hash']:
            raise FrameworkError('recovery_authority_changed', 'Historical recovery must retain the exact model request')
        policy = saved['policy']['model_transport']
    return validate_policy(policy)


def retry_after(value, clock):
    try:
        seconds = float(value)
        return max(0, seconds) if math.isfinite(seconds) else 0
    except (ValueError, TypeError):
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return max(0, stamp.timestamp() - clock)
        except (ValueError, TypeError, OverflowError):
            return 0


def failure(conn, operation, policy):
    """Classify only protocol/transport facts, never assistant scientific text."""
    if operation['profile'].get('effect_type') or not operation['attempts']:
        return None
    attempt = operation['attempts'][-1]
    captured = next((r for r in operation.get('responses', []) if r['attempt_number'] == attempt['number']), None)
    if captured:
        raw = json.loads(captured['raw_json']); status = raw.get('status_code')
        if not isinstance(status, int) or 200 <= status < 300:
            return None
        codes = set()
        try:
            body = json.loads(base64.b64decode(raw['body_base64']))
            error = body.get('error') if isinstance(body, dict) else None
            if isinstance(error, dict):
                codes = {str(error.get(k, '')).casefold() for k in ('code', 'type')}
        except (ValueError, TypeError, KeyError):
            pass
        transient = (policy.get('protocol') == PROTOCOL and status in policy['http_statuses']
                     and not codes & PERMANENT_CODES)
        return {'code': 'provider_http_error', 'http_status': status, 'message': f'Model service returned HTTP {status}',
                'provider_error_codes': sorted(c for c in codes if c),
                'retryable': transient, 'raw_id': captured['raw_id'],
                'retry_after': {k.lower(): v for k, v in raw.get('headers', {}).items()}.get('retry-after')}
    receipt = row(conn, "SELECT evidence_json FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status IN ('not_sent','outcome_unknown')",
                  (operation['operation_id'], attempt['number']))
    evidence = json.loads(receipt['evidence_json']) if receipt else {}
    if attempt['transport_status'] == 'not_sent':
        return {'code': 'not_sent', 'message': evidence.get('message', 'Connection failed before HTTP'),
                'retryable': bool(evidence.get('proof'))}
    transfer = evidence.get('transfer') or {}
    closed = (attempt['transport_status'] == 'outcome_unknown' and transfer.get('transport_closed') is True
              and transfer.get('request_fingerprint') == operation['prepared']['request_fingerprint']
              and transfer.get('response_complete') is False and transfer.get('error_type') in NETWORK_ERRORS)
    return {'code': 'outcome_unknown', 'message': evidence.get('message', 'Original request has an unresolved outcome'),
            'retryable': bool(closed and policy.get('protocol') == PROTOCOL and policy.get('retry_closed_unknown')),
            'transport_closed': bool(closed)}


def state(conn, operation, *, clock=None, policy=None):
    clock = time.time() if clock is None else clock
    policy = operation_policy(conn, operation) if policy is None else validate_policy(policy)
    count = len(operation['attempts']); maximum = policy.get('max_attempts', 1)
    detail = failure(conn, operation, policy)
    if operation.get('selected_raw_id') or not count:
        status = 'response_ready' if operation.get('selected_raw_id') else 'ready'
    elif not detail or not detail['retryable'] or not policy.get('enabled'):
        status = 'not_retryable'
    elif count >= maximum:
        status = 'retry_exhausted'
    else:
        due = operation['attempts'][-1].get('retry_at')
        status = 'retry_waiting' if due is not None and clock < due else 'retry_ready'
    return {'status': status, 'operation_id': operation['operation_id'], 'attempts_used': count,
            'max_attempts': maximum, 'remaining_attempts': max(0, maximum-count),
            'retry_at': operation['attempts'][-1].get('retry_at') if count else None,
            'last_failure': detail, 'next_attempt_quote_microusd': operation['prepared']['quote']['cost_bound_microusd'],
            'held_microusd': sum(a['held_microusd'] for a in operation['attempts']),
            'cost_microusd': sum(a['cost_microusd'] for a in operation['attempts'])}


def schedule(conn, operation, *, clock, rng=random.uniform):
    policy = operation_policy(conn, operation)
    value = state(conn, operation, clock=clock, policy=policy)
    if value['status'] not in {'retry_ready', 'retry_waiting'} or value['retry_at'] is not None:
        return value
    number = value['attempts_used']; jitter = policy.get('jitter_fraction', 0)
    delay = policy['backoff_seconds'][number-1] * rng(1-jitter, 1+jitter)
    due = clock + max(delay, retry_after((value['last_failure'] or {}).get('retry_after'), clock))
    evidence = {'policy': policy, 'request_hash': operation['request_hash'], 'failure': value['last_failure'], 'retry_at': due}
    with transaction(conn):
        existing = row(conn, "SELECT evidence_json FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status='retry_scheduled'", (operation['operation_id'], number))
        if existing:
            due = json.loads(existing['evidence_json'])['retry_at']
        else:
            conn.execute('INSERT INTO execution_transport_receipts VALUES(?,?,?,?,?,?)',
                         ('tr-'+digest([operation['operation_id'], number, 'retry_scheduled'])[:32], operation['operation_id'], number,
                          'retry_scheduled', canonical(evidence), now()))
        conn.execute('UPDATE execution_attempts SET retry_at=? WHERE operation_id=? AND number=?', (due, operation['operation_id'], number))
    return {**value, 'retry_at': due, 'status': 'retry_waiting' if clock < due else 'retry_ready'}


def retained_transport(conn, operation):
    """A scoped policy permits progress, never releases an unknown fee."""
    policy = operation_policy(conn, operation)
    if not (policy.get('protocol') == PROTOCOL and policy.get('enabled') and operation.get('selected_raw_id')):
        return False
    for attempt in operation['attempts']:
        if attempt['transport_status'] == 'dispatching':
            return False
        if attempt['billing_status'] == 'billing_unknown' or attempt['transport_status'] == 'outcome_unknown':
            scoped = {**operation, 'attempts': [a for a in operation['attempts'] if a['number'] <= attempt['number']]}
            if not (failure(conn, scoped, policy) or {}).get('retryable'):
                return False
    return True


def dispatch_blockers(conn, execution_id):
    """Allow a worker to reach authorized recovery without forgiving liabilities.

    This is a dispatch projection, not scientific completion or settlement.
    R2 still claims the original next attempt and enforces its timing/budgets.
    """
    from .operations import OperationService
    from .retained_liabilities import unresolved
    jobs = [r['job_id'] for r in rows(conn, 'SELECT job_id FROM jobs WHERE execution_id=?', (execution_id,))]
    problems = unresolved(conn, job_ids=jobs)
    recoverable = set()
    for identity in {p['operation_id'] for p in problems}:
        if not row(conn, 'SELECT 1 FROM execution_operations WHERE operation_id=?', (identity,)):
            continue
        operation = OperationService(conn).get(identity)
        policy = operation_policy(conn, operation)
        if (operation['execution_id'] != execution_id or policy.get('protocol') != PROTOCOL
                or not policy.get('enabled') or state(conn, operation)['status'] not in {'retry_ready', 'retry_waiting'}):
            continue
        # Every retained uncertain attempt needs its own proof, not just the last.
        uncertain = [a for a in operation['attempts'] if a['transport_status'] in {'dispatching', 'outcome_unknown'}
                     or a['billing_status'] == 'billing_unknown']
        if any(not (failure(conn, {**operation, 'attempts': [x for x in operation['attempts']
                    if x['number'] <= a['number']]}, policy) or {}).get('retryable') for a in uncertain):
            continue
        if not attempt_budget(conn, operation)['budget_blockers']:
            recoverable.add(identity)
    return [p for p in problems if p['operation_id'] not in recoverable]


def attempt_budget(conn, operation):
    """Read the same three balances enforced again by the atomic send claim."""
    from .service import RuntimeService
    scope_ids=['topic','run:'+operation['execution_id'],operation['action_scope_id']]
    budgets=[RuntimeService(conn).budget(scope) for scope in scope_ids]
    quote=operation['prepared']['quote']['cost_bound_microusd']
    blocked=[b['scope_id'] for b in budgets if b['blocked'] or b['available_microusd'] is None
             or b['available_microusd'] < quote]
    return {'scopes':budgets,'budget_blockers':blocked,'next_attempt_quote_microusd':quote}


def transport_view(conn, operation_id):
    """Project small transport facts without loading frozen prompts or successful bodies."""
    operation=row(conn,"SELECT operation_id,execution_id,action_scope_id,request_hash,recovery_policy_json,"
        "json_extract(profile_json,'$.effect_type') AS effect_type,"
        "json_extract(prepared_json,'$.request_fingerprint') AS fingerprint,"
        "json_extract(prepared_json,'$.quote.cost_bound_microusd') AS quote,"
        "json_extract(request_json,'$.output_contract.role') AS role FROM execution_operations WHERE operation_id=?",(operation_id,))
    operation.update(profile={'effect_type':operation.pop('effect_type')},
        recovery_policy=json.loads(operation.pop('recovery_policy_json')),
        prepared={'request_fingerprint':operation.pop('fingerprint'),'quote':{'cost_bound_microusd':operation.pop('quote')}})
    operation['attempts']=rows(conn,'SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY number',(operation_id,))
    selected=(row(conn,'SELECT raw_id FROM execution_response_selections WHERE operation_id=?',(operation_id,))
              if has_table(conn,'execution_response_selections') else None)
    if selected is None:
        selected=row(conn,"SELECT raw_id FROM execution_raw_responses WHERE operation_id=? "
            "AND (json_extract(raw_json,'$.status_code') BETWEEN 200 AND 299 OR ?) ORDER BY rowid LIMIT 1",
            (operation_id,bool(operation['profile']['effect_type'])))
    operation['selected_raw_id']=selected['raw_id'] if selected else None
    operation['responses']=[]
    if operation['attempts'] and not selected:
        raw=row(conn,"SELECT raw_id,attempt_number,raw_json FROM execution_raw_responses WHERE operation_id=? AND attempt_number=?",
                (operation_id,operation['attempts'][-1]['number']))
        if raw:operation['responses'].append(raw)
    return operation


def execution_status(conn, execution, *, detail=True):
    """Small current recovery projection for the existing execution views."""
    latest=row(conn,'SELECT operation_id FROM execution_attempts WHERE execution_id=? ORDER BY rowid DESC LIMIT 1',
               (execution['execution_id'],)) if has_table(conn,'execution_attempts') else None
    operation=transport_view(conn,latest['operation_id']) if latest else None
    transport=state(conn,operation) if operation else {'held_microusd': 0}
    if transport.get('status') in {'retry_ready','retry_waiting','retry_exhausted'}:
        budget=attempt_budget(conn,operation)
        return {**transport,**budget,'status':'budget_exceeded' if budget['budget_blockers'] else transport['status']}
    if has_table(conn, 'execution_commands'):
        from ..policy.failure_recovery import resolved
        failures = rows(conn, "SELECT result_json FROM execution_commands WHERE execution_id=? AND kind='task_failure' ORDER BY rowid DESC",
                        (execution['execution_id'],))
        failure = next((f for f in failures if not resolved(conn, json.loads(f['result_json']))), None)
        if failure and execution.get('status') in {'waiting', 'failed', 'paused'}:
            value = json.loads(failure['result_json'])
            return {**value, 'status': 'waiting_reconciliation' if value['next_action'] == 'pause_for_reconciliation' else
                    'waiting_engineering' if value['next_action'] == 'isolate_and_replan' else
                    'scientific_revision' if value['category'] == 'scientific_revision' else 'rerouting',
                    'held_microusd': transport['held_microusd']}
    if (execution.get('status') == 'running' and has_table(conn, 'policy_steps')
            and (operation or {}).get('role') not in {'output_correction', 'topic_core_draft', 'topic_core_review'}):
        step = row(conn, 'SELECT decision_json FROM policy_steps WHERE policy_run_id=? ORDER BY step DESC LIMIT 1',
                   ((execution.get('command') or {}).get('policy_run_id'),))
        decision = json.loads(step['decision_json'] or '{}') if step else {}
        params = decision.get('parameters', {})
        if decision.get('action') == 'seek_evidence' and (params.get('evidence_target') or params.get('members')):
            return {'status': 'gathering_evidence', 'held_microusd': transport['held_microusd']}
    if not operation:
        return None
    role=operation['role']
    if role in {'topic_core_draft', 'topic_core_review'}:
        revision = row(conn, "SELECT json_extract(json_extract(request_json,'$.user'),'$.review_packet.artifact.core_recovery') AS context FROM execution_operations WHERE operation_id=?",
                       (operation['operation_id'],))
        if revision and revision['context']:
            return {'status': 'revising_core', 'revision': json.loads(revision['context']),
                    'held_microusd': transport['held_microusd'], 'cost_microusd': transport['cost_microusd']}
    if role == 'output_correction':
        correction = row(conn, "SELECT json_extract(json_extract(request_json,'$.user'),'$.mode') AS mode FROM execution_operations WHERE operation_id=?",
                         (operation['operation_id'],))
        if correction and correction['mode'] == 'schema_repair':
            return {'status': 'correcting_output', 'operation_id': operation['operation_id'],
                    'held_microusd': transport['held_microusd'], 'cost_microusd': transport['cost_microusd']}
    if role in {'topic_core_review','output_correction'}:
        origin=(row(conn,"SELECT json_extract(json_extract(request_json,'$.user'),'$.origin_operation_id') AS origin "
                    "FROM execution_operations WHERE operation_id=?",(operation['operation_id'],))['origin']
                if role=='output_correction' else operation['operation_id'])
        if origin:
            if not detail:
                if role=='output_correction' and row(conn,"SELECT 1 FROM execution_operations WHERE operation_id=? "
                        "AND json_extract(request_json,'$.output_contract.role')='topic_core_review'",(origin,)):
                    published=(row(conn,"SELECT status FROM policy_topic_core_records WHERE kind='core_review' AND call_id=?",(origin,))
                               if has_table(conn,'policy_topic_core_records') else None)
                    completed=row(conn,"SELECT status,json_extract(result_json,'$.number') AS number FROM execution_processing "
                        "WHERE operation_id=? AND processor_version LIKE 'output-correction/v1:%' ORDER BY rowid DESC LIMIT 1",(origin,))
                    current_status=('scientific_revision' if published and published['status']=='needs_revision' else
                        'review_complete' if published else 'review_ready_for_gate' if completed and completed['status']=='valid' else
                        'review_incomplete' if completed and completed['number']==2 else 'review_completing')
                    return {'status':current_status,'origin_operation_id':origin,
                            'held_microusd':transport['held_microusd']}
                return None
            from ..policy.core_review_completion import progress
            try:
                review=progress(conn,origin)
            except (FrameworkError,ValueError):
                return None  # Other drafts and valid ordinary Reviews use their own projections.
            if transport['status']=='not_retryable' and review.get('existing_round_pending'):
                return {**transport,'review_completion':review}
            return {**review,'held_microusd':transport['held_microusd'],'cost_microusd':transport['cost_microusd']}
    return None


def preview(conn, execution_id):
    """Read-only policy adoption preview, including exact historical failures."""
    from .operations import OperationService
    from .service import RuntimeService
    from ..policy.core_review_completion import completion_basis
    runtime = RuntimeService(conn); execution = runtime.get_execution(execution_id)
    if not execution:
        raise FrameworkError('execution_missing', execution_id)
    blockers=[]; bindings={}; transport=[]; reviews=[]
    from ..policy.research_rounds import require_active_execution
    try:
        require_active_execution(conn,execution)
    except FrameworkError as error:
        blockers.append({'code':error.code,'message':str(error)})
    if execution['status'] not in {'paused', 'waiting'} or execution['inflight'] or (execution.get('worker') or {}).get('lease_valid'):
        blockers.append({'code': 'recovery_execution_active', 'message': 'Pause and drain the execution before adopting recovery'})
    if authorization(conn, execution_id):
        blockers.append({'code': 'recovery_already_authorized', 'message': 'Resume the existing authority; its counters cannot be reset'})
    for item in rows(conn, 'SELECT operation_id FROM execution_operations WHERE execution_id=? ORDER BY rowid', (execution_id,)):
        operation = OperationService(conn).get(item['operation_id'])
        if operation['profile'].get('effect_type'):
            continue
        status = state(conn, operation, policy=DEFAULT_MODEL)
        if status['status'] in {'retry_ready', 'retry_waiting', 'retry_exhausted'}:
            status.update(attempt_budget(conn,operation))
            transport.append(status)
            if status['budget_blockers']:
                blockers.append({'code':'budget_exceeded','operation_id':item['operation_id'],
                    'message':'The next attempt exceeds an original authorized budget scope',
                    'scope_ids':status['budget_blockers']})
            if status['status']=='retry_exhausted':
                blockers.append({'code':'model_retry_exhausted','operation_id':item['operation_id'],
                    'message':'The original four-attempt limit is exhausted; adoption cannot reset it'})
            bindings[item['operation_id']] = {'request_hash': operation['request_hash'],
                'attempts_used': len(operation['attempts']), 'raw_ids': [r['raw_id'] for r in operation['responses']]}
        if (operation['request'].get('output_contract') or {}).get('role') == 'topic_core_review':
            try:
                basis = completion_basis(conn, item['operation_id'])
            except (FrameworkError, ValueError):
                continue
            from .correction import core_review_completion_preflight
            quote = core_review_completion_preflight(conn, item['operation_id'],automatic=True)
            if quote.get('budget_blockers'):
                blockers.append({'code':'budget_exceeded','operation_id':item['operation_id'],
                    'message':'Core Review completion has insufficient authorized budget',
                    'details':quote['budget_blockers']})
            reviews.append({'operation_id': item['operation_id'], 'missing_checks': basis['missing_checks'],
                            'max_rounds': 2, 'preflight': quote})
            bindings[item['operation_id']] = {'request_hash': operation['request_hash'],
                'attempts_used': len(operation['attempts']), 'raw_ids': [r['raw_id'] for r in operation['responses']]}
    budget=runtime.budget()
    if budget['blocked'] or budget['available_microusd'] is None or budget['available_microusd'] <= 0:
        blockers.append({'code':'budget_exceeded','message':'Existing budget cannot fund recovery'})
    value={'protocol': AUTHORITY, 'execution_id': execution_id, 'config_sha256': execution['config_sha256'],
        'control_revision': execution['control_revision'], 'round_id': execution['config'].get('round_id'),
        'policy': {'model_transport': deepcopy(DEFAULT_MODEL), 'core_review_completion': deepcopy(DEFAULT_REVIEW)},
        'operation_bindings': bindings, 'transport': transport, 'core_reviews': reviews, 'budget': budget,
        'blocking_reasons': blockers, 'applicable': not blockers, 'real_model_calls': 0,
        'next_action': 'resume_after_apply', 'holds_released': False}
    return {**value, 'preview_id': digest(value)}


def apply(conn, execution_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user'):
    """Append an authorization; never edit an old config, response or fee."""
    from .service import RuntimeService
    runtime=RuntimeService(conn)
    request={'execution_id':execution_id,'expected_preview_id':expected_preview_id,
             'expected_control_revision':expected_control_revision,'reason':reason,'actor':actor}
    if not reason.strip():
        raise FrameworkError('recovery_reason_required','Record why this bounded recovery policy is adopted')
    with transaction(conn):
        saved=runtime._command(idempotency_key,request)
        if saved is not None:
            return saved
        value=preview(conn,execution_id)
        if not value['applicable'] or value['preview_id'] != expected_preview_id or value['control_revision'] != expected_control_revision:
            raise FrameworkError('recovery_preview_conflict','Recovery preview is blocked or stale; inspect a fresh preview')
        from ..policy.research_rounds import require_active_execution
        require_active_execution(conn,runtime.get_execution(execution_id))
        revision=expected_control_revision+1
        receipt={**value,'control_revision':revision,'original_control_revision':expected_control_revision,
                 'status':'recovery_ready','actor':actor,'reason':reason}
        runtime._receipt(idempotency_key,request,AUTHORITY,execution_id,receipt)
        conn.execute("UPDATE execution_state SET desired_control='pause',control_revision=?,acknowledged_revision=? WHERE execution_id=?",
                     (revision,revision,execution_id))
        conn.execute("UPDATE jobs SET status='paused' WHERE job_id=?",(execution_id,))
        conn.execute('INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)',
                     (execution_id,revision,'model_recovery',reason,now()))
        runtime._event(AUTHORITY,execution_id,{'preview_id':expected_preview_id,'command_id':idempotency_key})
        return receipt
