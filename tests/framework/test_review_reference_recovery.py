from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.correction import consumed_output_receipt, correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.review_reference_recovery import correct, specification, PROTOCOL
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from tests.framework.test_output_correction import env


OWN = 'packet:/target/payload/measurement'
UPSTREAM = 'packet:/upstream/0/payload/claim'


def task():
    packet = {'required_criteria': ['scope'], 'evidence': [], 'target': {'version_id': 'method', 'kind': 'method', 'payload': {'measurement': 'Short standalone tasks'}},
              'upstream': [{'version_id': 'idea', 'kind': 'idea', 'payload': {'claim': 'A broader target population'}}]}
    item = {'type': 'object', 'properties': {
        'verdict': {'enum': ['partial', 'pass']}, 'reason': {'type': 'string'},
        'required_changes': {'type': 'array', 'items': {'type': 'string'}},
        'artifact_refs': {'type': 'array', 'items': {'enum': [OWN, UPSTREAM]}, 'minItems': 1},
        'rubric': {'type': 'object', 'properties': {'responsible_version': {'enum': ['method', 'idea']},
            'required_by': {'type': 'string'}}, 'required': ['responsible_version', 'required_by'], 'additionalProperties': False}},
        'required': ['verdict', 'reason', 'required_changes', 'artifact_refs', 'rubric'], 'additionalProperties': False}
    schema = {'type': 'object', 'properties': {'items': {'type': 'object', 'properties': {'scope': item},
        'required': ['scope'], 'additionalProperties': False}, 'carried_limits': {'type': 'array', 'items': {'type': 'string'}}},
        'required': ['items', 'carried_limits'], 'additionalProperties': False}
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture/v1')
    output = {'items': {'scope': {'verdict': 'partial', 'reason': 'Population and measurement do not match.',
        'required_changes': ['Repair the population or measurement.'], 'artifact_refs': [UPSTREAM],
        'rubric': {'responsible_version': 'method', 'required_by': 'method_to_proposal'}}}, 'carried_limits': []}
    return canonical({'packet': packet, 'role': 'reviewer', 'stage': 'method'}), contract, output


def capture(client, responses, *, first_shape=False):
    user, contract, output = task()
    client.db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (canonical({'reviewer_id': 'reviewer'}),))
    client.db.conn.commit()
    initial = deepcopy(output)
    if first_shape:
        del initial['carried_limits']
        responses.extend([initial, {'repairs': [{'field': '/carried_limits', 'operation': 'set', 'value': []}]}])
    else:
        responses.append(initial)
    assert client.complete_json('review', user, job_id='origin', kind='research_reviewer', output_contract=contract) == output
    return client.last_call_id, output


def addition():
    return {'additions': [{'criterion': 'scope', 'references': [OWN]}]}


@pytest.mark.parametrize('route_problem', ['missing_reference', 'missing_route', 'invalid_responsibility', 'successor_missing_route'])
def test_routing_reference_gap_uses_original_slots_and_preserves_scientific_items(env, route_problem):
    db, client, responses, sent, _ = env
    db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (canonical({'reviewer_id': 'reviewer'}),))
    db.conn.commit()
    user, contract, output = task()
    request = json.loads(user)
    own = 'packet:/target/payload/steps'
    request['packet']['target']['payload']['steps'] = ['A declared comparison']
    protocol = 'design-repair-routing/v3' if route_problem == 'successor_missing_route' else 'design-repair-routing/v2'
    request['packet']['review_routing_protocol'] = protocol
    output['items']['scope']['artifact_refs'].append(own)
    route = {'criterion': 'scope', 'action': 'plan_local', 'responsible_version': 'method',
        'affected_fields': ['steps'], 'conflict_refs': [UPSTREAM],
        'reason': 'The current measure does not match the target.',
        'epistemic_status': 'design_requirement', 'verification_stage': 'design'}
    output['repair_routing'] = {'protocol': protocol, 'blockers': [route]}
    schema = json.loads(json.dumps(contract.output_schema))
    schema['properties']['items']['properties']['scope']['properties']['artifact_refs']['items']['enum'].append(own)
    schema['properties']['repair_routing'] = {'type': 'object', 'properties': {
        'protocol': {'const': protocol},
        'blockers': {'type': 'array', 'items': {'type': 'object', 'properties': {
            k: {'type': 'array', 'items': {'type': 'string'}} if isinstance(v, list)
            else {'type': 'string'} for k, v in route.items()},
            'required': list(route), 'additionalProperties': False}}},
        'required': ['protocol', 'blockers'], 'additionalProperties': False}
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture/v1')
    if route_problem in {'missing_route', 'successor_missing_route'}:
        output['repair_routing']['blockers'] = []
    elif route_problem == 'invalid_responsibility':
        output['repair_routing']['blockers'][0]['responsible_version'] = 'unrelated'
    responses.append(deepcopy(output))
    client.complete_json('review', canonical(request), job_id='origin', kind='research_reviewer', output_contract=contract)
    origin = client.last_call_id
    if route_problem == 'missing_reference':
        responses.append({'additions': [{'criterion': 'routing:0', 'references': [own]}]})
    else:
        corrected = {**route, 'responsible_version': 'method',
                     'conflict_refs': [UPSTREAM] if route_problem == 'successor_missing_route' else [UPSTREAM, own]}
        responses.append({'additions': [{'criterion': 'route:scope', 'route': corrected}]})
    from edara.framework.execution.output import processed_receipt
    saved = OperationService(db.conn).get(origin)
    assert specification(saved['request'], processed_receipt(db.conn, origin)['result'])
    result = correct(client, origin, job_id='origin')
    assert result['items'] == output['items']
    from edara.framework.research.repair_routing import normalize_review_output
    normalized = normalize_review_output(deepcopy(result), request['packet'])
    assert normalized['repair_routing']['blockers'][0]['conflict_refs'] == [UPSTREAM, own]
    assert len(sent) == 2
    assert correct(client, origin, job_id='origin') == result
    assert len(sent) == 2


@pytest.mark.parametrize('first_shape', [False, True])
def test_append_only_preserves_negative_judgment_and_replays_without_spending(env, first_shape):
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=first_shape)
    raw_before = OperationService(db.conn).get(origin)['raw']
    history_before = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    changes = db.conn.total_changes
    preview = correction_preview(db.conn, origin)
    assert preview['recovery_kind'] == PROTOCOL and preview['remaining_attempts'] == 2 - first_shape
    assert db.conn.total_changes == changes
    responses.append(addition())
    result = correct(client, origin, job_id='origin')
    expected = deepcopy(previous); expected['items']['scope']['artifact_refs'].append(OWN)
    assert result == expected
    assert len(sent) == 2 + first_shape
    budget = RuntimeService(db.conn).budget()
    assert consumed_output_receipt(db.conn, origin)['result'] == expected
    assert correct(client, origin, job_id='origin') == expected
    assert RuntimeService(db.conn).budget() == budget and len(sent) == 2 + first_shape
    after = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(r in after for r in history_before)
    assert OperationService(db.conn).get(origin)['raw'] == raw_before


@pytest.mark.parametrize('bad', [
    {'additions': [{'criterion': 'scope', 'references': [UPSTREAM]}]},
    {'additions': [{'criterion': 'scope', 'references': ['packet:/target/payload/absent']}]},
    {'additions': []},
    {'items': {'scope': {'verdict': 'pass'}}},
])
def test_last_slot_cannot_change_responsibility_or_rebuy_a_review(env, bad):
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    responses.append(bad)
    with pytest.raises(OutputIssue):
        correct(client, origin, job_id='origin')
    with pytest.raises(OutputIssue):
        correct(client, origin, job_id='origin')
    assert len(sent) == 3
    assert correction_preview(db.conn, origin)['remaining_attempts'] == 0
    assert consumed_output_receipt(db.conn, origin)['result'] == previous


def test_unknown_correction_keeps_its_original_slot(env):
    # The common R2 transport checks are exercised by raising after dispatch.
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    responses.append(RuntimeError('uncertain after dispatch'))
    with pytest.raises(Exception):
        correct(client, origin, job_id='origin')
    responses.append(addition())
    with pytest.raises(Exception):
        correct(client, origin, job_id='origin')
    assert len(sent) == 3


def test_no_new_opinion_for_complete_or_invalid_reference_scope(env):
    _, client, responses, _, _ = env
    user, contract, output = task()
    request = {'user': user, 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    output['items']['scope']['artifact_refs'].append(OWN)
    assert specification(request, output) == []
    output['items']['scope']['artifact_refs'] = ['packet:/outside']
    with pytest.raises(OutputIssue):
        specification(request, output)


def test_original_review_consumer_revalidates_completed_negative_finding(env, monkeypatch):
    from edara.framework.research import reviews
    from edara.framework.execution.review_reference_recovery import missing_reference
    db, client, responses, sent, _ = env
    origin, previous = capture(client, responses, first_shape=True)
    packet = json.loads(task()[0])['packet']
    def validate(value, criteria, packet, *, arbiter):
        if missing_reference(value['items']['scope'], packet):
            error = FrameworkError('review_output_invalid', 'Missing responsible-version citation')
            error.diagnostics = {'classification': PROTOCOL}
            raise error
        return value
    monkeypatch.setattr(reviews, '_validate_output', validate)
    responses.append(addition())
    result = reviews._validate_or_complete_references(db, client, previous, ['scope'], packet,
        job_id='origin', operation_id=origin)
    assert result['items']['scope']['verdict'] == 'partial'
    assert result['items']['scope']['required_changes'] == previous['items']['scope']['required_changes']
    assert len(sent) == 3


@pytest.mark.parametrize('final_response', ['citations', 'new_judgment', 'unknown', 'capacity_rejection'])
def test_two_judgment_free_capacity_rejections_allow_one_reduced_citation_child(env, monkeypatch, final_response):
    from edara.framework.research.references import with_review_catalog, reference_aliases, REVIEW_REFERENCE_FIELDS
    from edara.framework.execution.output import process_captured
    from tests.framework.test_capacity_recovery import rejection
    from tests.framework.test_execution_operations import _raw
    db, client, _, _, _ = env
    user, contract, output = task()
    packet = with_review_catalog(json.loads(user)['packet'])
    contract = contract.model_copy(update={'reference_aliases': reference_aliases(packet),
                                           'reference_fields': REVIEW_REFERENCE_FIELDS})
    aliases = contract.reference_aliases
    alias = next(k for k, v in aliases.items() if v == UPSTREAM).split('-')[0]
    original = deepcopy(output); original['items']['scope']['artifact_refs'] = [alias]
    db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (canonical({'reviewer_id': 'reviewer'}),))
    db.conn.commit()
    sends = []
    async def send(prepared, profile):
        sends.append(prepared.body['max_tokens'])
        if len(sends) in (2, 3):
            return rejection(prepared)
        if len(sends) == 4 and final_response == 'unknown':
            raise RuntimeError('Uncertain citation child after dispatch')
        if len(sends) == 4 and final_response == 'capacity_rejection':
            return rejection(prepared)
        value = original if len(sends) == 1 else addition() if final_response == 'citations' else {'verdict': 'pass'}
        return _raw(prepared, content=canonical(value), model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with monkeypatch.context() as old:
        from edara.framework.execution import shape_recovery as shape
        if hasattr(shape, 'CONTEXT_PROTOCOL'):
            old.setattr(shape, 'PROTOCOL', shape.CONTEXT_PROTOCOL)
        old.setattr('edara.framework.execution.output_projection._short_evidence_aliases', lambda *a, **k: {})
        with pytest.raises(FrameworkError):
            client.complete_json('review', canonical({'packet': packet, 'role': 'reviewer', 'stage': 'method'}),
                job_id='origin', kind='research_reviewer', output_contract=contract)
    origin = client.last_call_id
    assert len(sends) == 3
    failures = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    holds = RuntimeService(db.conn).budget()['unknown_hold_microusd']
    assert holds > 0
    process_captured(db.conn, origin, job_id='origin')
    preview = correction_preview(db.conn, origin)
    assert preview['attempt_limit'] == 3 and preview['remaining_attempts'] == 1
    if final_response != 'citations':
        for _ in range(2):
            with pytest.raises(FrameworkError):
                correct(client, origin, job_id='origin')
        assert sends == [4096, 4096, 2048, 1024]
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] >= holds
        after = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
        assert all(r in after for r in failures)
        return
    completed = correct(client, origin, job_id='origin')
    assert completed['items']['scope'] == {**output['items']['scope'], 'artifact_refs': [UPSTREAM, OWN]}
    assert sends == [4096, 4096, 2048, 1024]
    assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] == holds
    assert consumed_output_receipt(db.conn, origin)['result'] == completed
    assert correct(client, origin, job_id='origin') == completed and len(sends) == 4
    from edara.framework.execution.operations import _profile_authorized
    from edara.framework.domain.live import ModelProfile
    receipt = consumed_output_receipt(db.conn, origin)
    child = OperationService(db.conn).get(receipt['correction_operation_id'])
    config = {'runtime_config_schema': 'execution-config/v1', 'profile': client.profile.model_dump(mode='json')}
    profile = ModelProfile.model_validate(child['profile'])
    assert _profile_authorized(db.conn, config, profile, child['request'])
    with pytest.raises(FrameworkError):
        _profile_authorized(db.conn, config, profile.model_copy(update={'max_output_tokens': 1025}), child['request'])
    after = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
    assert all(r in after for r in failures)


def test_two_schema_attempts_before_reference_gap_allow_one_bounded_citation_child(env):
    db, client, responses, sent, _ = env
    db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (canonical({'reviewer_id': 'reviewer'}),))
    db.conn.commit()
    user, contract, output = task()
    initial = deepcopy(output)
    del initial['carried_limits']
    bad_schema_repair = {'repairs': [{'field': '/carried_limits', 'operation': 'set', 'value': 'not-a-list'}]}
    good_schema_repair = {'repairs': [{'field': '/carried_limits', 'operation': 'set', 'value': []}]}
    responses.extend([initial, bad_schema_repair, good_schema_repair])
    assert client.complete_json('review', user, job_id='origin', kind='research_reviewer', output_contract=contract) == output
    origin = client.last_call_id
    preview = correction_preview(db.conn, origin)
    assert preview['recovery_kind'] == PROTOCOL
    assert preview['attempt_limit'] == 3 and preview['remaining_attempts'] == 1
    responses.append(addition())
    completed = correct(client, origin, job_id='origin')
    expected = deepcopy(output); expected['items']['scope']['artifact_refs'].append(OWN)
    assert completed == expected
    assert len(sent) == 4
    assert consumed_output_receipt(db.conn, origin)['result'] == completed
    assert correct(client, origin, job_id='origin') == completed and len(sent) == 4
