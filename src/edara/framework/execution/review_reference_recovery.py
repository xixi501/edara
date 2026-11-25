"""Append missing responsibility citations within the original R2 repair slots.

The original Reviewer selects citations. Every other captured field stays exact;
the original scientific consumer, not this technical receipt, decides acceptance.
"""
from __future__ import annotations

import json
from copy import deepcopy

from ..domain.contracts import FrameworkError
from .output_contract import OutputContract, OutputIssue, decode_output, strict_equal
from .store import canonical, digest, row, rows, transaction, now, has_table

PROTOCOL = 'review-reference-completion/v1'
SYSTEM = '''Add only the missing field citations for the listed existing Reviewer findings.
Use the exact original ReviewPacket and responsible_version. Select actual fields that
support each existing finding. Existing verdicts, reasons, requirements, responsibility,
deadlines and references are immutable; the system retains them without regeneration.
Return only the requested additions matching output_schema. Negative findings remain
negative. Do not reinterpret findings, invent references or claim scientific acceptance.'''


def missing_reference(item, packet):
    """Classify a missing own-version citation; invalid/out-of-scope refs still fail."""
    from ..research.reviews import _valid_ref
    rubric = item.get('rubric') or {}
    versions = [packet['target'], *packet.get('upstream', [])]
    indices = [i for i, v in enumerate(versions) if v['version_id'] == rubric.get('responsible_version')]
    refs = item.get('artifact_refs')
    if len(indices) != 1 or not isinstance(refs, list) or not refs or any(
            not isinstance(r, str) or not _valid_ref(r, packet) for r in refs):
        return None
    prefix = 'packet:/target/payload/' if indices[0] == 0 else f'packet:/upstream/{indices[0]-1}/payload/'
    return prefix if not any(r.startswith(prefix) for r in refs) else None


def _inline_refs(node, root, seen=frozenset()):
    from .output_diagnostics import _resolved
    if isinstance(node, dict):
        if '$ref' in node and node['$ref'] not in seen:
            ref = node['$ref']
            return _inline_refs(_resolved(node, root), root, seen | {ref})
        return {k: _inline_refs(v, root, seen) for k, v in node.items() if k != '$defs'}
    if isinstance(node, list):
        return [_inline_refs(v, root, seen) for v in node]
    return deepcopy(node)


def specification(request, value):
    contract = OutputContract.model_validate(request['output_contract'])
    if contract.role != 'research_reviewer' or contract.correction_policy:
        return []
    decode_output(value, contract)  # Other structural defects retain their original path.
    packet = json.loads(request['user'])['packet']
    from ..research.reviews import _valid_ref
    from .output_diagnostics import _resolved
    root = contract.output_schema
    properties = _resolved(root['properties']['items'], root)['properties']
    result = []
    for criterion, item in sorted(value.get('items', {}).items()):
        prefix = missing_reference(item, packet)
        if prefix is None:
            continue
        crit_schema = _resolved(properties[criterion], root)
        ref_field = _resolved(crit_schema['properties']['artifact_refs'], root)
        ref_items = _resolved(ref_field['items'], root)
        allowed = ref_items.get('enum', [])
        allowed = sorted(r for r in allowed if isinstance(r, str) and r.startswith(prefix) and _valid_ref(r, packet))
        if not allowed:
            raise OutputIssue('No frozen responsible-version citation can complete this finding')
        result.append({'criterion': criterion, 'allowed_references': allowed,
                       'finding': deepcopy(item)})
    from ..research.repair_routing import (DESIGN_V2, FIELD_BOUND_PROTOCOLS, FIELD_DIRECTORY_PROTOCOLS,
                                          _validate_blocker, bind_route_fields, required_routes, routing_reference_specs)
    result.extend(routing_reference_specs(value, packet))
    protocol = packet.get('review_routing_protocol')
    if protocol in FIELD_BOUND_PROTOCOLS:
        criteria = set(packet['required_criteria'])
        nonpass = required_routes(value, packet)
        supplied = value.get('repair_routing') or {}
        routes = supplied.get('blockers', [])
        if protocol in FIELD_DIRECTORY_PROTOCOLS and supplied.get('protocol') != protocol:
            routes = []
        if protocol in FIELD_DIRECTORY_PROTOCOLS:
            routes = [bind_route_fields(route, packet) for route in routes]
        covered = {route['criterion'] for route in routes if isinstance(route, dict)
            and _validate_blocker(route, packet, criteria, nonpass, value['items'].get(route.get('criterion')))}
        covered.update(routes[spec['route_index']]['criterion'] for spec in result if 'route_index' in spec)
        routing_schema = _resolved(root['properties']['repair_routing'], root)
        blockers_schema = _resolved(routing_schema['properties']['blockers'], root)
        for criterion in sorted(nonpass - covered):
            schema = _inline_refs(blockers_schema['items'], root)
            schema['properties']['criterion'] = {'const': criterion}
            responsible = (value['items'][criterion].get('rubric') or {}).get('responsible_version')
            if responsible:
                schema['properties']['responsible_version'] = {'const': responsible}
            result.append({'criterion': 'route:' + criterion, 'route_criterion': criterion,
                'route_schema': schema, 'finding': deepcopy(value['items'][criterion])})
    return result


def _basis(conn, operation_id):
    from .operations import OperationService
    from .output_diagnostics import _resolved
    from .shape_recovery import receipt as shape_receipt
    from .output import processed_receipt
    operations = OperationService(conn)
    origin = operations.get(operation_id)
    if not origin or not origin['request'].get('output_contract'):
        return None
    contract = OutputContract.model_validate(origin['request']['output_contract'])
    if contract.role != 'research_reviewer' or contract.correction_policy:
        return None
    root = contract.output_schema
    items = _resolved(root.get('properties', {}).get('items', {}), root).get('properties', {})
    from ..research.repair_routing import FIELD_DIRECTORY_PROTOCOLS
    packet = json.loads(origin['request']['user'])['packet']
    if (packet.get('review_routing_protocol') not in FIELD_DIRECTORY_PROTOCOLS
            and not any('rubric' in _resolved(item, root).get('properties', {}) for item in items.values())):
        return None
    captured = operations.captured_response(operation_id)
    if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
        return None
    previous = shape_receipt(conn, operation_id, include_superseded=True)
    previous = previous or processed_receipt(conn, operation_id)
    specs = specification(origin['request'], previous['result'])
    return (origin, contract, previous, specs) if specs else None


def _rejected_shape(conn, origin, number):
    """Verify a captured transport rejection with no scientific response."""
    from .operations import OperationService
    from .correction import captured_capacity_failure
    from .shape_recovery import validate_request as validate_shape_request
    saved = row(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?',
                (origin['operation_id'], f'output-correction/v1:{number}'))
    if not saved or saved['status'] != 'invalid' or saved['error_code'] != 'model_context_exceeded':
        return False
    fact = json.loads(saved['result_json'])
    if not fact.get('capacity_failure'):
        return False
    child = OperationService(conn).get(fact['correction_operation_id'])
    failure = captured_capacity_failure(conn, child)
    if not failure or failure != fact['capacity_failure']:
        return False
    validate_shape_request(conn, child['job_id'], child['request'])
    return True


def _prior_schema_pair_without_reference_attempt(conn, origin):
    facts = rows(conn, "SELECT status,result_json FROM execution_processing WHERE operation_id=? "
        "AND processor_version IN ('output-correction/v1:1', 'output-correction/v1:2')",
        (origin['operation_id'],))
    if len(facts) < 2:
        return False
    return (any(fact['status'] == 'valid' for fact in facts)
            and all(json.loads(fact['result_json'] or '{}').get('protocol') != PROTOCOL for fact in facts))


def _prior_rejected_schema(conn, origin, prior_number, basis):
    if _rejected_shape(conn, origin, prior_number):
        return True
    saved = row(conn, 'SELECT status,result_json FROM execution_processing WHERE operation_id=? AND processor_version=?',
                (origin['operation_id'], f'output-correction/v1:{prior_number}'))
    if not saved or saved['status'] != 'invalid':
        return False
    fact = json.loads(saved['result_json'] or '{}')
    return fact.get('protocol') != PROTOCOL and (basis[2].get('correction_number') or 0) > prior_number


def _limit(conn, origin):
    # Two schema requests can run (capacity rejections or failed-then-valid schema repair)
    # before reference completion has used any slot; allow one bounded citation-only child.
    return 3 if (all(_rejected_shape(conn, origin, number) for number in (1, 2))
                 or _prior_schema_pair_without_reference_attempt(conn, origin)) else 2


def _capacity(conn, origin, number):
    if number < 2:
        return None
    from .correction import captured_capacity_failure, COMPLETION_CAPACITY_PROTOCOL
    from .operations import OperationService
    saved = row(conn, 'SELECT result_json FROM execution_processing WHERE operation_id=? AND processor_version=?',
        (origin['operation_id'], f'output-correction/v1:{number-1}'))
    fact = json.loads(saved['result_json']) if saved else {}
    if not fact.get('capacity_failure'):
        return None
    child = OperationService(conn).get(fact['correction_operation_id'])
    failure = captured_capacity_failure(conn, child)
    if not failure or failure != fact['capacity_failure'] or failure['output_limit'] < 2:
        raise FrameworkError('output_correction_unbound', 'Citation capacity requires its exact reducible rejection')
    return {'rejection': failure, 'capacity': {'protocol': COMPLETION_CAPACITY_PROTOCOL,
        'origin_profile_sha256': digest(origin['profile']), 'max_output_tokens': failure['output_limit'] // 2}}


def _profile(origin, capacity):
    from .correction import _completion_profile
    return _completion_profile(origin, capacity['capacity'] if capacity else None)


def profile_authority(conn, request, profile):
    material = json.loads(request.get('user', '{}'))
    if material.get('protocol') != PROTOCOL:
        return None
    from .operations import OperationService
    slot = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
        (f"output-correction:{material['origin_operation_id']}:{material['correction_number']}",))
    if not slot:
        raise FrameworkError('output_correction_unbound', 'A reduced citation profile requires its registered slot')
    validate_request(conn, json.loads(slot['result_json'])['job_id'], request)
    origin = OperationService(conn).get(material['origin_operation_id'])
    expected = _profile(origin, _capacity(conn, origin, material['correction_number']))
    if expected.model_dump(mode='json') != profile.model_dump(mode='json'):
        raise FrameworkError('output_correction_unbound', 'Only the exact proved child output reduction is permitted')
    return origin['profile']


def _recovery_original_request(request):
    user = request.get('user', '')
    if not isinstance(user, str):
        return {k: request[k] for k in ('system', 'user')}
    try:
        payload = json.loads(user)
    except ValueError:
        return {k: request[k] for k in ('system', 'user')}
    pkt = payload.get('packet') if isinstance(payload, dict) else None
    if not isinstance(pkt, dict):
        return {k: request[k] for k in ('system', 'user')}
    cand_ev = pkt.get('candidate_evidence')
    from ..research.repair_routing import DESIGN_V4
    if not (pkt.get('review_routing_protocol') == DESIGN_V4
            or isinstance(cand_ev, dict) and cand_ev.get('protocol') in {'candidate-evidence/v3', 'candidate-evidence/v4', 'candidate-evidence/v5', 'candidate-evidence/v6'}):
        return {k: request[k] for k in ('system', 'user')}
    if isinstance(cand_ev, dict) and 'work_library' in cand_ev:
        cand_ev['work_library_count'] = len(cand_ev.pop('work_library') or {})
    if isinstance(cand_ev, dict) and isinstance(cand_ev.get('dependencies'), list):
        for dep in cand_ev['dependencies']:
            exploration = dep.get('exploration') if isinstance(dep, dict) else None
            if not isinstance(exploration, dict) or not isinstance(exploration.get('queries'), list):
                continue
            compact_queries = []
            for query in exploration['queries']:
                if not isinstance(query, dict):
                    compact_queries.append(query)
                    continue
                kept = {k: v for k, v in query.items() if k not in {'works', 'source_results'}}
                if isinstance(query.get('source_results'), list):
                    kept['source_results'] = [
                        {k: v for k, v in part.items() if k != 'works'}
                        | ({'work_count': len(part['works'])} if isinstance(part.get('works'), list) and 'work_count' not in part else {})
                        if isinstance(part, dict) else part
                        for part in query['source_results']
                    ]
                compact_queries.append(kept)
            exploration['queries'] = compact_queries
    return {'system': request['system'], 'user': json.dumps(payload, ensure_ascii=False, sort_keys=True)}


def _material(basis, number, *, capacity=None):
    origin, contract, previous, specs = basis
    choices = []
    for spec in specs:
        fields = {'criterion': {'const': spec['criterion']}}
        if 'route_schema' in spec:
            fields['route'] = spec['route_schema']
        else:
            fields['references'] = {'type': 'array', 'minItems': 1, 'uniqueItems': True,
                                    'items': {'enum': spec['allowed_references']}}
        choices.append({'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False})
    schema = {'type': 'object', 'properties': {'additions': {'type': 'array', 'minItems': len(specs),
        'maxItems': len(specs), 'items': {'oneOf': choices}}}, 'required': ['additions'], 'additionalProperties': False}
    return {'protocol': PROTOCOL, 'mode': 'schema_repair', 'origin_operation_id': origin['operation_id'],
        'correction_number': number, 'source_raw_id': previous['raw_id'],
        'source_processing_id': previous['processing_id'], 'preserved_output_sha256': digest(previous['result']),
        'original_request': _recovery_original_request(origin['request']),
        'missing_references': specs, 'output_schema': schema,
        **({'capacity_recovery': capacity} if capacity else {})}


def _contract(material):
    return OutputContract(role='output_correction', schema=material['output_schema'], semantic_validator=PROTOCOL)


def _system(material):
    if any('route_schema' in spec for spec in material['missing_references']):
        return ('Complete only the requested routing metadata or missing citations for frozen scientific findings. '
            'For requested route entries return only bounded routing metadata for the frozen finding. '
            'Choose the responsible editable fields, existing supporting references and feasible repair action from '
            'the supplied packet and schema. Existing scientific findings, required changes and rubric responsibility '
            'are immutable. For reference entries return only additions to existing citations. '
            'A route is not scientific approval. Never default all gaps to local editing.')
    return SYSTEM


def _apply(basis, material, additions):
    additions = decode_output(additions, _contract(material))['payload']['additions']
    expected = {s['criterion']: s for s in basis[3]}
    if len(additions) != len(expected) or {a['criterion'] for a in additions} != set(expected):
        raise OutputIssue('Each existing finding needs exactly one citation addition')
    result = deepcopy(basis[2]['result'])
    for addition in additions:
        spec = expected[addition['criterion']]
        if 'route_index' in spec:
            result['repair_routing']['blockers'][spec['route_index']]['conflict_refs'].extend(addition['references'])
        elif 'route_criterion' in spec:
            protocol = json.loads(basis[0]['request']['user'])['packet']['review_routing_protocol']
            routing = result.setdefault('repair_routing', {'protocol': protocol, 'blockers': []})
            routing['blockers'] = [r for r in routing['blockers'] if r.get('criterion') != spec['route_criterion']]
            routing['blockers'].append(addition['route'])
        else:
            result['items'][addition['criterion']]['artifact_refs'].extend(addition['references'])
    # The delta schema cannot express any edit to judgments or earlier citations.
    if specification(basis[0]['request'], result):
        raise OutputIssue('Responsible-version citations remain incomplete')
    return result


def _facts(conn, operation_id):
    if not has_table(conn, 'execution_processing'):
        return []
    return [r for r in rows(conn, 'SELECT * FROM execution_processing WHERE operation_id=? '
        "AND processor_version LIKE 'output-correction/v1:%' ORDER BY processor_version", (operation_id,))
        if json.loads(r['result_json'] or '{}').get('protocol') == PROTOCOL]


def validate_request(conn, job_id, request):
    from .service import RuntimeService
    material = json.loads(request['user'])
    origin_id, number = material['origin_operation_id'], material['correction_number']
    basis = _basis(conn, origin_id)
    if not basis or type(number) is not int or not 1 <= number <= _limit(conn, basis[0]):
        raise FrameworkError('output_correction_unbound', 'Reference completion exceeded its verified bounded slot allowance')
    origin = basis[0]
    capacity = _capacity(conn, origin, number)
    expected = _material(basis, number, capacity=capacity)
    if request['system'] != _system(expected) or not strict_equal(material, expected) or request['output_contract'] != _contract(expected).model_dump(mode='json', by_alias=True):
        raise FrameworkError('output_correction_unbound', 'Reference completion changed its exact captured finding or packet')
    from ..domain.live import PreparedModelCall
    from ..providers.live import verify_prepared_call
    from .output_wire import wire_messages
    verify_prepared_call(_profile(origin, capacity), PreparedModelCall.model_validate(request['prepared']),
                         messages=wire_messages(request), tools=[])
    for prior_number in range(1, number):
        prior = row(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?',
                    (origin_id, f'output-correction/v1:{prior_number}'))
        if not prior:
            raise FrameworkError('output_correction_unbound', 'Earlier correction must be durably settled')
        fact = json.loads(prior['result_json'])
        if fact.get('protocol') == PROTOCOL:
            if prior['status'] != 'invalid':
                raise FrameworkError('output_correction_unbound', 'Completed citations cannot be resampled')
        elif basis[2].get('correction_number') != prior_number and not _prior_rejected_schema(conn, origin, prior_number, basis):
            raise FrameworkError('output_correction_unbound', 'Prior correction is not the captured source of these findings')
    slot = RuntimeService(conn)._command(f'output-correction:{origin_id}:{number}', {
        'origin_operation_id': origin_id, 'request_hash': origin['request_hash'],
        'raw_hash': origin['raw']['raw_hash'], 'material': material})
    job = row(conn, 'SELECT payload FROM jobs WHERE job_id=?', (job_id,))
    payload = json.loads(job['payload']) if job else {}
    if not slot or slot['job_id'] != job_id and payload.get('origin_correction_job') != slot['job_id']:
        raise FrameworkError('output_correction_unbound', 'Reference completion must own its original repair slot')


def receipt(conn, operation_id, *, job_id=None):
    from .correction import _slot_operations
    from .operations import OperationService
    from .output import processed_receipt
    from .service import RuntimeService
    facts = [r for r in _facts(conn, operation_id) if r['status'] == 'valid']
    if not facts:
        return None
    if len(facts) != 1:
        raise FrameworkError('output_correction_receipt_conflict', 'Only one citation completion may succeed')
    basis = _basis(conn, operation_id)
    saved = facts[0]; fact = json.loads(saved['result_json'])
    operations = OperationService(conn); child = operations.get(fact['correction_operation_id'])
    if child['profile'] != _profile(basis[0], _capacity(conn, basis[0], fact['number'])).model_dump(mode='json'):
        raise FrameworkError('output_correction_unbound', 'Citation completion changed its original Reviewer profile')
    if job_id:
        operations._binding(basis[0], job_id, publish=False)
    validate_request(conn, child['job_id'], child['request'])
    material = json.loads(child['request']['user'])
    slot = RuntimeService(conn)._command(f"output-correction:{operation_id}:{material['correction_number']}", {
        'origin_operation_id': operation_id, 'request_hash': basis[0]['request_hash'],
        'raw_hash': basis[0]['raw']['raw_hash'], 'material': material})
    if _slot_operations(conn, slot['job_id']) != [{'operation_id': child['operation_id']}]:
        raise FrameworkError('output_correction_receipt_conflict', 'Citation receipt must bind the unique original repair operation')
    captured = processed_receipt(conn, child['operation_id'], job_id=child['job_id'])
    result = _apply(basis, material, captured['result'])
    number = material['correction_number']
    expected = {'protocol': PROTOCOL, 'number': number, 'correction_operation_id': child['operation_id'],
        'before': basis[2]['result'], 'after': result, 'preserved_output_sha256': digest(basis[2]['result'])}
    if (not strict_equal(fact, expected) or saved['processor_version'] != f'output-correction/v1:{number}'
            or saved['raw_id'] != basis[0]['raw']['raw_id'] or saved['error_code'] or saved['error']
            or saved['processing_id'] != 'process-' + digest([operation_id, saved['raw_id'], saved['processor_version']])[:32]):
        raise FrameworkError('output_correction_receipt_conflict', 'Citation receipt differs from its immutable delta')
    return {**captured, 'result': result, 'origin_operation_id': operation_id,
        'correction_operation_id': child['operation_id'], 'correction_number': number,
        'correction_receipt_id': saved['processing_id'], 'semantic_validation_required': True,
        'metadata': {'reference_completion': PROTOCOL, 'scientific_fields_preserved': True}}


def correct(client, operation_id, *, job_id):
    from .correction import _child, _append
    from .context import job_scope, require_job
    from .operations import OperationService
    from .service import RuntimeService
    conn = client.db.conn
    saved = receipt(conn, operation_id, job_id=job_id)
    if saved:
        client.last_output_receipt = saved
        return saved['result']
    basis = _basis(conn, operation_id)
    if not basis or client.profile.model_dump(mode='json') != basis[0]['profile']:
        raise FrameworkError('output_correction_unbound', 'Citations require the exact original Reviewer and packet')
    origin = basis[0]
    OperationService(conn)._binding(origin, job_id, publish=False)
    completed = rows(conn, 'SELECT processor_version FROM execution_processing WHERE operation_id=? '
        "AND processor_version LIKE 'output-correction/v1:%'", (operation_id,))
    start = max([int(r['processor_version'].rsplit(':', 1)[1]) for r in completed] or [0]) + 1
    try:
        for number in range(start, _limit(conn, origin) + 1):
            capacity = _capacity(conn, origin, number)
            material = _material(basis, number, capacity=capacity)
            from copy import copy
            child_client = copy(client)
            child_client.profile = _profile(origin, capacity)
            child, saved_op = _child(conn, origin, number, material, job_id)
            try:
                with job_scope(client.db, child, reference_existing=True):
                    additions = child_client.complete_json(_system(material), canonical(material), job_id=child,
                        kind='output_correction', operation_id=saved_op, output_contract=_contract(material))
                child_id = child_client.last_call_id
                result = _apply(basis, material, additions)
            except OutputIssue as error:
                child_id = child_client.last_call_id
                op = OperationService(conn).get(child_id)
                if not op or op['request']['user'] != canonical(material) or not op.get('raw'):
                    raise
                _append(conn, origin, number, child_id, {'protocol': PROTOCOL, 'number': number,
                    'diagnostics': error.diagnostics}, error=error)
                with transaction(conn):
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=?", (str(error), now(), child))
                continue
            require_job(conn, job_id, publish=True)
            RuntimeService(conn).check_job_dependencies(job_id)
            _append(conn, origin, number, child_id, {'protocol': PROTOCOL, 'number': number,
                'before': basis[2]['result'], 'after': result, 'preserved_output_sha256': digest(basis[2]['result'])})
            with transaction(conn):
                conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?", (canonical(result), now(), child))
            client.last_output_receipt = receipt(conn, operation_id, job_id=job_id)
            return result
        raise OutputIssue('Original correction slots exhausted before citation completion', classification='correction_exhausted')
    finally:
        client.last_call_id = operation_id


def preview(conn, operation_id):
    from .correction import _history, _request_quote, _slot_operations
    from .operations import OperationService
    try:
        basis = _basis(conn, operation_id)
        if not basis:
            return None
        saved = receipt(conn, operation_id)
        history = _history(conn, operation_id)
        used = len(history); limit = _limit(conn, basis[0]); remaining = max(0, limit - used)
        pending = None
        for number, slot in history:
            if not row(conn, 'SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?',
                       (operation_id, f'output-correction/v1:{number}')):
                children = _slot_operations(conn, json.loads(slot['result_json'])['job_id'])
                pending = OperationService(conn).get(children[0]['operation_id']) if len(children) == 1 else {}
                break
        uncertain = pending is not None and pending.get('transport_status') in {'dispatching', 'outcome_unknown'}
        quote = {}
        if not saved and pending is None and remaining:
            capacity = _capacity(conn, basis[0], used + 1)
            material = _material(basis, used + 1, capacity=capacity)
            quote = _request_quote(conn, basis[0], basis[2], material, _contract(material), _system(material), PROTOCOL,
                capacity=capacity['capacity'] if capacity else None)
        return {**quote, 'mode': 'schema_repair', 'recovery_kind': PROTOCOL,
            'status': 'corrected_pending_consumer' if saved else 'waiting_original_correction' if uncertain else
                'available_to_original_consumer' if remaining or pending is not None else 'exhausted',
            'remaining_attempts': remaining, 'attempt_limit': limit, 'consumer_valid': bool(saved), 'consumer_correctable': not saved,
            'repair_fields': [s['criterion'] for s in basis[3]], 'scientific_fields_preserved': True,
            'existing_attempt_pending': pending is not None,
            'model_calls_required': 0 if saved or pending and pending.get('raw') else 1,
            'semantic_validation_required': True}
    except FrameworkError:
        return None
