"""Reduce output allocation after a complete, judgment-free context rejection.

Uses the existing correction slots, processing receipts and consumer bindings.
Logical messages, scientific schema and reviewer identity remain unchanged.
"""
from __future__ import annotations

from copy import copy
import json

from ..domain.contracts import FrameworkError
from .read_scope import memoized_read
from .store import canonical, digest, has_table, now, row, transaction

PROTOCOL = 'model-capacity-recovery/v1'
FIELD = 'capacity_recovery'
BOUND_PROTOCOL = 'observed-output-bound/v1'


@memoized_read
def _observed_bound(conn, operation_id, profile):
    """Reuse transport capacity, not the earlier task's scientific answer."""
    from .operations import OperationService
    origin = OperationService(conn).get(operation_id)
    if not origin or origin['profile'] != profile:
        raise FrameworkError('capacity_bound_unbound', 'Observed capacity belongs to another frozen model profile')
    proof = receipt(conn, operation_id)
    if not proof:
        raise FrameworkError('capacity_bound_unbound', 'Observed capacity needs a verified successful recovery receipt')
    child = OperationService(conn).get(proof['correction_operation_id'])
    ceiling = proof['capacity_recovery']['capacity']['max_output_tokens']
    if child['prepared']['output_limit'] != ceiling:
        return None  # A smaller budget allocation did not exercise this ceiling.
    return {'protocol': BOUND_PROTOCOL, 'operation_id': operation_id,
            'processing_id': proof['correction_receipt_id'], 'raw_id': proof['raw_id'],
            'profile_sha256': digest(profile), 'output_limit': ceiling}


def observed_bound(conn, profile):
    """Read existing receipts only; old operations retain their original quote."""
    if not has_table(conn, 'execution_processing'):
        return None
    from .store import rows
    values = []
    for saved in rows(conn, "SELECT DISTINCT p.operation_id FROM execution_processing p "
                      "JOIN execution_operations o ON o.operation_id=p.operation_id "
                      "WHERE o.profile_json=? AND p.status='valid' AND json_extract(p.result_json,'$.protocol')=?",
                      (canonical(profile), PROTOCOL)):
        bound = _observed_bound(conn, saved['operation_id'], profile)
        if bound:
            values.append(bound)
    return min(values, key=lambda v: (v['output_limit'], v['operation_id'])) if values else None


def validate_observed_bound(conn, profile, request):
    decision = (request.get('prepared') or {}).get('capacity_decision') or {}
    bound = (decision.get('budget_snapshot') or {}).get('observed_output_bound')
    if bound is not None:
        if not isinstance(bound, dict) or bound != _observed_bound(conn, bound.get('operation_id'), profile):
            raise FrameworkError('capacity_bound_unbound', 'The output bound must retain its exact successful recovery proof')


def _basis(conn, operation_id, number):
    from .operations import OperationService
    from .correction import captured_capacity_failure, COMPLETION_CAPACITY_PROTOCOL
    operations = OperationService(conn)
    origin = operations.get(operation_id)
    if (number not in (1, 2) or not origin or origin['profile'].get('effect_type')
            or origin['request'].get(FIELD) or not origin['request'].get('output_contract')
            or not captured_capacity_failure(conn, origin)):
        raise FrameworkError('capacity_recovery_unbound', 'Only an original captured rejection without a model answer can reduce output')
    rejected = origin
    if number == 2:
        prior = row(conn, 'SELECT status,result_json FROM execution_processing WHERE operation_id=? AND processor_version=?',
                    (operation_id, 'output-correction/v1:1'))
        fact = json.loads(prior['result_json']) if prior else {}
        if not prior or prior['status'] != 'invalid' or fact.get('protocol') != PROTOCOL:
            raise FrameworkError('capacity_recovery_unbound', 'The second slot requires its retained first capacity failure')
        rejected = operations.get(fact['correction_operation_id'])
        validate_request(conn, rejected['job_id'], rejected['request'])
        if fact.get('rejection') != captured_capacity_failure(conn, rejected):
            raise FrameworkError('capacity_recovery_unbound', 'The first failure proof changed')
    failure = captured_capacity_failure(conn, rejected)
    if not failure or failure['output_limit'] < 2:
        raise FrameworkError('capacity_recovery_exhausted', 'No positive smaller output allocation remains')
    material = {'protocol': PROTOCOL, 'mode': 'capacity_recovery', 'origin_operation_id': operation_id,
                'correction_number': number, 'rejection': failure,
                'capacity': {'protocol': COMPLETION_CAPACITY_PROTOCOL,
                    'origin_profile_sha256': digest(origin['profile']),
                    'max_output_tokens': failure['output_limit'] // 2}}
    return origin, material


def validate_request(conn, job_id, request, profile=None):
    from .correction import _completion_profile
    from .service import RuntimeService
    material = request.get(FIELD)
    if not isinstance(material, dict):
        raise FrameworkError('capacity_recovery_unbound', 'The child must carry its exact capacity authority')
    origin, expected = _basis(conn, material.get('origin_operation_id'), material.get('correction_number'))
    logical = {k: v for k, v in origin['request'].items() if k != 'prepared'}
    actual = {k: v for k, v in request.items() if k not in {'prepared', FIELD}}
    if material != expected or actual != logical:
        raise FrameworkError('capacity_recovery_unbound', 'Capacity recovery cannot change the original messages, schema or channel')
    slot = RuntimeService(conn)._command(f"output-correction:{origin['operation_id']}:{material['correction_number']}",
        {'origin_operation_id': origin['operation_id'], 'request_hash': origin['request_hash'],
         'raw_hash': origin['raw']['raw_hash'], 'material': material})
    job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (job_id,))
    payload = json.loads(job['payload']) if job else {}
    if not slot or slot['job_id'] != job_id and payload.get('origin_correction_job') != slot['job_id']:
        raise FrameworkError('capacity_recovery_unbound', 'The child must own its original correction slot')
    if profile is not None and profile.model_dump(mode='json') != _completion_profile(origin, material['capacity']).model_dump(mode='json'):
        raise FrameworkError('capacity_recovery_unbound', 'Only the recorded reduction of the original output ceiling is permitted')
    return origin['profile']


@memoized_read
def receipt(conn, operation_id, *, job_id=None):
    from .correction import consumed_output_receipt, _slot_operations
    from .operations import OperationService
    from ..domain.live import ModelProfile
    if not has_table(conn, 'execution_processing'):
        return None
    saved = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND status='valid' "
                "AND json_extract(result_json,'$.protocol')=? ORDER BY rowid DESC LIMIT 1", (operation_id, PROTOCOL))
    if not saved:
        return None
    fact = json.loads(saved['result_json']); number = fact['number']
    origin, material = _basis(conn, operation_id, number)
    operations = OperationService(conn)
    child = operations.get(fact['correction_operation_id'])
    validate_request(conn, child['job_id'], child['request'], ModelProfile.model_validate(child['profile']))
    slot = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
               (f'output-correction:{operation_id}:{number}',))
    if _slot_operations(conn, json.loads(slot['result_json'])['job_id']) != [{'operation_id': child['operation_id']}]:
        raise FrameworkError('capacity_recovery_unbound', 'A capacity slot must have one child operation')
    proof = consumed_output_receipt(conn, child['operation_id'])
    expected = {'correction_operation_id': child['operation_id'], 'protocol': PROTOCOL, 'number': number,
                'material': material, 'child_raw_id': proof['raw_id'], 'child_processing_id': proof['processing_id']}
    if (saved['raw_id'] != origin['raw']['raw_id'] or saved['result_json'] != canonical(expected)
            or saved['processor_version'] != f'output-correction/v1:{number}'
            or saved['processing_id'] != 'process-' + digest([operation_id, origin['raw']['raw_id'], saved['processor_version']])[:32]
            or saved['error_code'] is not None or saved['error'] is not None):
        raise FrameworkError('capacity_recovery_unbound', 'The success receipt must bind the exact rejected and consumed responses')
    if job_id:
        operations._binding(origin, job_id, publish=False)
    return {**proof, 'origin_operation_id': operation_id, 'correction_operation_id': child['operation_id'],
            'correction_number': number, 'correction_receipt_id': saved['processing_id'],
            'capacity_recovery': material, 'semantic_validation_required': True}


def correct(client, operation_id, *, job_id):
    from .correction import _child, _append, _completion_profile, captured_capacity_failure, consumed_output_receipt
    from .context import job_scope, require_job
    from .operations import OperationService
    conn = client.db.conn
    saved = receipt(conn, operation_id, job_id=job_id)
    if saved:
        return saved
    try:
        for number in (1, 2):
            origin, material = _basis(conn, operation_id, number)
            child, saved_op = _child(conn, origin, number, material, job_id)
            child_client = copy(client)
            child_client.profile = _completion_profile(origin, material['capacity'])
            try:
                with job_scope(client.db, child, reference_existing=True):
                    child_client.complete_json(origin['request']['system'], origin['request']['user'],
                        job_id=child, kind='output_correction', operation_id=saved_op,
                        output_contract=origin['request']['output_contract'], capacity_recovery=material)
            except FrameworkError as error:
                failed = OperationService(conn).get(child_client.last_call_id) if child_client.last_call_id else None
                rejected = captured_capacity_failure(conn, failed)
                if not rejected:
                    raise
                _append(conn, origin, number, failed['operation_id'],
                        {'protocol': PROTOCOL, 'number': number, 'rejection': rejected}, error=error)
                with transaction(conn):
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=?", (str(error), now(), child))
                continue
            proof = consumed_output_receipt(conn, child_client.last_call_id)
            require_job(conn, job_id, publish=True)
            _append(conn, origin, number, child_client.last_call_id, {'protocol': PROTOCOL, 'number': number,
                'material': material, 'child_raw_id': proof['raw_id'], 'child_processing_id': proof['processing_id']})
            with transaction(conn):
                conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                             (canonical({'capacity_recovery_of': operation_id, 'raw_id': proof['raw_id']}), now(), child))
            return receipt(conn, operation_id, job_id=job_id)
        raise FrameworkError('capacity_recovery_exhausted', 'Both original output recovery slots were consumed')
    finally:
        client.last_call_id = operation_id


def retained_rejection(conn, operation):
    """Only registered, verified capacity work exempts the exact rejection hold."""
    from .correction import captured_capacity_failure, _history
    if not operation or not captured_capacity_failure(conn, operation):
        return False
    binding = operation['request'].get(FIELD)
    if binding:
        from ..domain.live import ModelProfile
        validate_request(conn, operation['job_id'], operation['request'], ModelProfile.model_validate(operation['profile']))
    else:
        history = _history(conn, operation['operation_id'])
        if not history:
            return False
        number, slot = history[0]
        origin, expected = _basis(conn, operation['operation_id'], number)
        request = {'origin_operation_id': origin['operation_id'], 'request_hash': origin['request_hash'],
                   'raw_hash': origin['raw']['raw_hash'], 'material': expected}
        if slot['request_hash'] != digest(request):
            return False
    return True


def preview(conn, operation_id):
    from .correction import _history, _request_quote
    from .output_contract import OutputContract
    from ..policy.failure_recovery import correction_allowance
    try:
        origin, _ = _basis(conn, operation_id, 1)
        history = _history(conn, operation_id)
        saved = receipt(conn, operation_id)
        pending = [number for number, _ in history if not row(conn,
            'SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?',
            (operation_id, f'output-correction/v1:{number}'))]
        remaining = min(2-len(history), correction_allowance(conn, origin))
        number = pending[0] if pending else len(history)+1
        material = _basis(conn, operation_id, number)[1] if number <= 2 and not saved else None
        quote = (_request_quote(conn, origin, {}, {}, OutputContract.model_validate(origin['request']['output_contract']),
                 origin['request']['system'], PROTOCOL, capacity=material['capacity'], user=origin['request']['user'])
                 if material and not pending else {})
        return {**quote, 'mode': 'capacity_recovery', 'status': 'corrected_pending_consumer' if saved else
                'available_to_original_consumer' if remaining or pending else 'exhausted',
                'remaining_attempts': max(0, remaining), 'consumer_valid': bool(saved),
                'existing_attempt_pending': bool(pending), 'semantic_validation_required': True,
                'model_calls_required': 0 if saved else 1,
                'next_output_limit': material['capacity']['max_output_tokens'] if material else None,
                'retained_fee_microusd': sum(a['held_microusd'] for a in origin['attempts'])}
    except FrameworkError:
        return None
