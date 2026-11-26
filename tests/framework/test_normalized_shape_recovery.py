"""Representation repair composes with bounded field recovery, not new opinions."""
from copy import deepcopy
import json

import pytest

from edara.framework.execution import shape_recovery as shape
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import consumed_output_receipt, _history
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.output_projection import projection_candidate, recover_projection
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.research.references import with_review_catalog
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_light_output_recovery import material, opinion, request_for


def fixture_output():
    request, contract = request_for(with_review_catalog(material()))
    raw = opinion()
    raw['items']['grounding'].update(verdict='partial', reason='Original scientific negative.',
        required_changes=['Retain this required change.'], evidence_ids=['e1'])
    raw['carried_limits'] = [{'text': 'Verify the independent unit in the subsequent method design.',
        'required_by': 'invalid-stage', 'evidence_refs': ['e1']}]
    return request, contract, raw


def review_job(db, identity):
    _job(db, identity)
    db.execute('UPDATE jobs SET payload=? WHERE job_id=?',
        (json.dumps({'reviewer_id': 'independent-fixture'}), identity))
    db.conn.commit()


def test_partial_projection_does_not_accept_bad_fields_or_change_negative():
    request, contract, raw = fixture_output()
    before = deepcopy(raw)
    assert recover_projection(raw, contract, request) is None
    projected = projection_candidate(raw, contract, request)
    assert raw == before
    assert projected['payload']['items']['grounding']['evidence_ids'] == ['evidence-original']
    assert projected['payload']['items']['grounding']['verdict'] == 'partial'
    assert [s['field'] for s in shape.specification(projected['payload'], contract)] == ['/carried_limits/0/required_by']
    wrong = {**request, 'output_contract': {**request['output_contract'], 'reference_aliases': {'e1-other': 'foreign'}}}
    assert projection_candidate(raw, contract, wrong)['payload']['items']['grounding']['evidence_ids'] == ['e1']


def sender(monkeypatch, *, repair=True):
    request, contract, raw = fixture_output()
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(packet))
        if packet.get('mode') == 'schema_repair':
            value = {'repairs': []}
            if packet['protocol'] == shape.PROTOCOL and shape.PROTOCOL != shape.LEGACY_PROTOCOL and repair:
                assert [s['field'] for s in packet['repair_specification']] == ['/carried_limits/0/required_by']
                assert packet['field_context'][0]['invalid_value'] == 'invalid-stage'
                assert packet['field_context'][0]['locked_context']['text'] == raw['carried_limits'][0]['text']
                assert 'Original scientific negative.' not in json.dumps(packet)
                value = {'repairs': [{'field': '/carried_limits/0/required_by', 'operation': 'set',
                    'value': 'method_to_proposal'}]}
        else:
            value = raw
        return _raw(prepared, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-normalized-recovery-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    return request, contract, raw, sent


def test_new_output_maps_references_before_purchasing_field_repair(db, monkeypatch):
    request, contract, raw, sent = sender(monkeypatch)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json(request['system'], request['user'], job_id='origin',
            kind='research_reviewer', output_contract=contract)
        assert result['items']['grounding']['verdict'] == 'partial'
        assert result['carried_limits'][0]['text'] == raw['carried_limits'][0]['text']
        assert len(sent) == 2
        receipt = consumed_output_receipt(db.conn, client.last_call_id)
        assert receipt['metadata']['representation_projection']
        money = RuntimeService(db.conn).budget()
        assert client.resume_operation(client.last_call_id, job_id='origin') == result
        assert len(sent) == 2 and RuntimeService(db.conn).budget() == money


@pytest.mark.parametrize('repair', [True, False])
def test_legacy_exhaustion_keeps_raw_costs_and_has_one_bounded_continuation(db, monkeypatch, repair):
    request, contract, raw, sent = sender(monkeypatch, repair=repair)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'PROTOCOL', shape.LEGACY_PROTOCOL)
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json(request['system'], request['user'], job_id='origin',
                    kind='research_reviewer', output_contract=contract)
        origin = client.last_call_id
        assert len(sent) == 3
    raw_before = [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')]
    failures_before = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")]
    costs_before = RuntimeService(db.conn).budget()['settled_cost_microusd']
    assert shape.slot_limit(db.conn, OperationService(db.conn).get(origin)) == 4
    with execution_scope(db, kind='continuation', budget_microusd=200_000):
        _job(db, 'consumer')
        if repair:
            result = client.resume_operation(origin, job_id='consumer')
            assert result['items']['grounding']['verdict'] == 'partial'
            assert result['items']['grounding']['required_changes'] == raw['items']['grounding']['required_changes']
            assert consumed_output_receipt(db.conn, origin)['correction_number'] == 3
            assert client.resume_operation(origin, job_id='consumer') == result
            assert len(sent) == 4
        else:
            for _ in range(2):
                with pytest.raises(OutputIssue, match='exhausted'):
                    client.resume_operation(origin, job_id='consumer')
            assert len(sent) == 5 and len(_history(db.conn, origin)) == 4
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')][:3] == raw_before
        assert [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")][:len(failures_before)] == failures_before
        assert RuntimeService(db.conn).budget()['settled_cost_microusd'] > costs_before


def test_legacy_failure_without_lost_projection_does_not_gain_slots(db, monkeypatch):
    request, contract, raw, sent = sender(monkeypatch, repair=False)
    raw['items']['grounding']['evidence_ids'] = ['evidence-original']
    raw['carried_limits'][0]['evidence_refs'] = ['evidence-original']
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'PROTOCOL', shape.LEGACY_PROTOCOL)
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json(request['system'], request['user'], job_id='origin',
                    kind='research_reviewer', output_contract=contract)
        origin = client.last_call_id
        assert shape.slot_limit(db.conn, OperationService(db.conn).get(origin)) == 2
        with pytest.raises(OutputIssue, match='exhausted'):
            client.resume_operation(origin, job_id='origin')
        assert len(sent) == 3


def null_fixture():
    from edara.framework.execution.output_contract import OutputContract
    schema = {'type': 'object', 'properties': {
        'verdict': {'enum': ['pass', 'partial']}, 'reason': {'type': 'string'},
        'rubric': {'type': 'object', 'properties': {
            'level': {'enum': ['major_gap', 'stage_adequate']},
            'required_by': {'enum': [None, 'proposal_to_plan_design']},
            'optional_note': {'type': ['null', 'string']}},
            'required': ['level', 'required_by', 'optional_note'], 'additionalProperties': False}},
        'required': ['verdict', 'reason', 'rubric'], 'additionalProperties': False,
        'allOf': [{'if': {'properties': {'verdict': {'const': 'partial'}}},
            'then': {'properties': {'rubric': {'properties': {
                'required_by': {'const': 'proposal_to_plan_design'}, 'level': {}, 'optional_note': {}}}}}}]}
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture-review/v1')
    raw = {'verdict': 'partial', 'reason': 'Original negative finding.',
           'rubric': {'level': 'major_gap', 'required_by': None, 'optional_note': None}}
    patches = {'repairs': [{'field': '/rubric/required_by', 'operation': 'set',
                           'value': 'proposal_to_plan_design'}]}
    return contract, raw, patches


def test_conditional_null_completion_preserves_valid_siblings():
    from edara.framework.execution.output_contract import decode_output
    contract, raw, patches = null_fixture()
    result = shape.apply_fields(raw, patches, shape.specification(raw, contract), contract)
    assert decode_output(result, contract)['payload'] == result
    assert result == {**raw, 'rubric': {**raw['rubric'], 'required_by': 'proposal_to_plan_design'}}
    # A whole-parent repair cannot exploit the unlocked null to revise siblings.
    whole = {'repairs': [{'field': '/rubric', 'operation': 'set',
        'value': {**result['rubric'], 'level': 'stage_adequate'}}]}
    with pytest.raises(OutputIssue, match='scientific judgment'):
        shape.apply_fields(raw, whole, [{'field': '/rubric', 'path': ['rubric'], 'operation': 'set'}], contract)


@pytest.mark.parametrize('field,value', [('optional_note', 'Invented note'),
                                       ('level', 'stage_adequate'), ('required_by', None)])
def test_valid_null_and_non_null_fields_stay_locked(field, value):
    contract, raw, patches = null_fixture()
    raw['rubric']['required_by'] = 'proposal_to_plan_design'
    spec = {'field': '/rubric/' + field, 'path': ['rubric', field], 'operation': 'set'}
    with pytest.raises(OutputIssue, match='scientific judgment'):
        shape.apply_fields(raw, {'repairs': [{'field': spec['field'], 'operation': 'set', 'value': value}]}, [spec], contract)


def test_paid_null_completion_recovery_keeps_failed_slot_and_charges(db, monkeypatch):
    contract, raw, patches = null_fixture()
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(packet))
        return _raw(prepared, content=json.dumps(patches if packet.get('mode') == 'schema_repair' else raw))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-null-retention-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    apply = shape.apply_fields
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin')
        with monkeypatch.context() as old:
            old.setattr(shape, 'apply_fields', lambda *a, **kw: apply(*a, **kw, complete_nulls=False))
            old.setattr(shape, '_null_retention_basis', lambda *a: None)
            with pytest.raises(OutputIssue, match='exhausted'):
                client.complete_json('Original review', '{}', job_id='origin', kind='research_reviewer', output_contract=contract)
        origin = client.last_call_id
        assert len(sent) == 3
    protected = ('execution_raw_responses', 'execution_settlements', 'execution_operations', 'execution_attempts')
    before = {t: [dict(r) for r in db.fetchall('SELECT * FROM ' + t + ' ORDER BY rowid')] for t in protected}
    failures = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")]
    budget = RuntimeService(db.conn).budget()['settled_cost_microusd']
    count = db.conn.total_changes
    assert shape.preview(db.conn, origin)['model_calls_required'] == 0
    assert db.conn.total_changes == count
    with execution_scope(db, kind='continuation', budget_microusd=200_000):
        review_job(db, 'consumer')
        result = client.resume_operation(origin, job_id='consumer')
        assert result == apply(raw, patches, shape.specification(raw, contract), contract)
        assert result['verdict'] == 'partial' and result['reason'] == raw['reason']
        receipt = consumed_output_receipt(db.conn, origin)
        assert receipt['metadata']['schema_recovery'] == shape.NULL_RETENTION
        assert receipt['correction_number'] == 1
        assert client.resume_operation(origin, job_id='consumer') == result
    assert len(sent) == 3 and len(_history(db.conn, origin)) == 2
    assert {t: [dict(r) for r in db.fetchall('SELECT * FROM ' + t + ' ORDER BY rowid')] for t in protected} == before
    assert [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")] == failures
    assert RuntimeService(db.conn).budget()['settled_cost_microusd'] == budget


def _rubric_conditional_contract(*, supports_future=False):
    from edara.framework.execution.output_contract import OutputContract
    levels = (['not_met', 'major_gap', 'stage_adequate', 'well_supported', 'pending']
              if supports_future else ['not_met', 'major_gap', 'stage_adequate', 'well_supported'])
    applicability = {'enum': ['current', 'future']} if supports_future else {'enum': ['current']}
    rubric_props = {
        'applicability': applicability,
        'level': {'enum': levels},
        'required_by': {'anyOf': [{'enum': ['proposal_to_plan_design']}, {'type': 'null'}]},
        'responsible_version': {'$ref': '#/$defs/enum_versions'},
        'verification_stage': {'anyOf': [{'enum': ['design']}, {'type': 'null'}]},
    }
    if not supports_future:
        all_of = [{
            'if': {'properties': {'verdict': {'const': 'pass'}}},
            'then': {'properties': {'rubric': {'properties': {
                **rubric_props,
                'level': {'enum': ['stage_adequate', 'well_supported']},
                'required_by': {'type': 'null'},
                'verification_stage': {'type': 'null'},
            }}}},
            'else': {'properties': {'required_changes': {'minItems': 1}, 'rubric': {'properties': {
                **rubric_props,
                'level': {'enum': ['not_met', 'major_gap']},
                'required_by': {'const': 'proposal_to_plan_design'},
                'verification_stage': {'const': 'design'},
            }}}},
        }]
    else:
        all_of = [
            {'if': {'properties': {'verdict': {'const': 'pass'}}},
             'then': {'properties': {'rubric': {'properties': {
                 **rubric_props,
                 'applicability': {'const': 'current'},
                 'level': {'enum': ['stage_adequate', 'well_supported']},
                 'required_by': {'type': 'null'},
                 'verification_stage': {'type': 'null'},
             }}}},
             'else': {'properties': {'required_changes': {'minItems': 1}}}},
            {'if': {'properties': {'verdict': {'enum': ['partial', 'insufficient', 'misaligned']},
                                   'rubric': {'properties': {'applicability': {'const': 'current'}},
                                              'additionalProperties': True}}},
             'then': {'properties': {'rubric': {'properties': {
                 **rubric_props,
                 'level': {'enum': ['not_met', 'major_gap']},
                 'required_by': {'const': 'proposal_to_plan_design'},
                 'verification_stage': {'const': 'design'},
             }}}}},
            {'if': {'properties': {'rubric': {'properties': {'applicability': {'const': 'future'}},
                                              'additionalProperties': True}}},
             'then': {'properties': {'rubric': {'properties': {
                 **rubric_props,
                 'level': {'const': 'pending'},
                 'required_by': {'enum': ['plan_to_execution']},
                 'verification_stage': {'enum': ['design', 'preparation', 'execution']},
             }}}}},
        ]
    item = {
        'type': 'object',
        'properties': {
            'verdict': {'enum': ['pass', 'partial', 'insufficient', 'misaligned']},
            'reason': {'type': 'string', 'minLength': 1},
            'required_changes': {'type': 'array', 'items': {'type': 'string', 'minLength': 1}, 'minItems': 0},
            'rubric': {
                'type': 'object',
                'properties': rubric_props,
                'required': ['level', 'applicability', 'responsible_version', 'required_by', 'verification_stage'],
                'additionalProperties': False,
            },
        },
        'required': ['verdict', 'reason', 'required_changes', 'rubric'],
        'additionalProperties': False,
        'allOf': all_of,
    }
    schema = {
        'type': 'object',
        'properties': {'items': {'type': 'object', 'properties': {
            'rubric:dat-01': deepcopy(item),
            'rubric:prb-01': deepcopy(item),
        }, 'required': ['rubric:dat-01', 'rubric:prb-01'], 'additionalProperties': False}},
        'required': ['items'],
        'additionalProperties': False,
        '$defs': {'enum_versions': {'enum': ['rv-proposal-1', 'rv-method-1']}},
    }
    return OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture-review/v1')


def test_v14_conditional_rubric_narrowing_missing_and_leaf_repairs_end_to_end(db, monkeypatch):
    """Reproduces v23 Seat 2 DeepSeek: active allOf/if/then/else constraints narrow both missing
    parent rubric schemas and invalid leaf fields under output-correction/v14, recovering in 1 slot."""
    contract = _rubric_conditional_contract(supports_future=False)
    missing_raw = {'items': {
        'rubric:dat-01': {'verdict': 'partial', 'reason': 'Missing data validation detail.', 'required_changes': ['Specify holdout split.']},
        'rubric:prb-01': {'verdict': 'pass', 'reason': 'Problem is well-scoped.', 'required_changes': []},
    }}
    proto, narrow = shape._choose_protocol(missing_raw, contract)
    assert proto == shape.CONSTRAINT_PROTOCOL
    by_field = {s['field']: s['schema'] for s in narrow}
    assert by_field['/items/rubric:dat-01/rubric']['properties']['level'] == {'enum': ['not_met', 'major_gap']}
    assert by_field['/items/rubric:dat-01/rubric']['properties']['required_by'] == {'const': 'proposal_to_plan_design'}
    assert by_field['/items/rubric:dat-01/rubric']['properties']['verification_stage'] == {'const': 'design'}
    assert by_field['/items/rubric:dat-01/rubric']['properties']['responsible_version'] == {'$ref': '#/$defs/enum_versions'}
    assert by_field['/items/rubric:prb-01/rubric']['properties']['level'] == {'enum': ['stage_adequate', 'well_supported']}
    assert by_field['/items/rubric:prb-01/rubric']['properties']['required_by'] == {'type': 'null'}
    assert by_field['/items/rubric:prb-01/rubric']['properties']['verification_stage'] == {'type': 'null'}

    # Leaf-level conditional violations (Attempt 2 shape in v23 Seat 2) must also narrow cleanly.
    leaf_raw = {'items': {
        'rubric:dat-01': {
            'verdict': 'partial', 'reason': 'Missing data validation detail.', 'required_changes': ['Specify holdout split.'],
            'rubric': {'applicability': 'current', 'level': 'stage_adequate', 'required_by': None,
                       'responsible_version': 'rv-proposal-1', 'verification_stage': None},
        },
        'rubric:prb-01': {
            'verdict': 'pass', 'reason': 'Problem is well-scoped.', 'required_changes': [],
            'rubric': {'applicability': 'current', 'level': 'stage_adequate', 'required_by': None,
                       'responsible_version': 'rv-proposal-1', 'verification_stage': None},
        },
    }}
    leaf_proto, leaf_specs = shape._choose_protocol(leaf_raw, contract)
    assert leaf_proto == shape.CONSTRAINT_PROTOCOL
    leaf_map = {s['field']: s['schema'] for s in leaf_specs}
    assert leaf_map == {
        '/items/rubric:dat-01/rubric/level': {'enum': ['not_met', 'major_gap']},
        '/items/rubric:dat-01/rubric/required_by': {'const': 'proposal_to_plan_design'},
        '/items/rubric:dat-01/rubric/verification_stage': {'const': 'design'},
    }

    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(packet))
        if packet.get('mode') != 'schema_repair':
            return _raw(prepared, content=json.dumps(missing_raw))
        assert packet['protocol'] == shape.CONSTRAINT_PROTOCOL
        return _raw(prepared, content=json.dumps({'repairs': [
            {'field': '/items/rubric:dat-01/rubric', 'operation': 'set', 'value': {
                'applicability': 'current', 'level': 'major_gap', 'required_by': 'proposal_to_plan_design',
                'responsible_version': 'rv-proposal-1', 'verification_stage': 'design'}},
            {'field': '/items/rubric:prb-01/rubric', 'operation': 'set', 'value': {
                'applicability': 'current', 'level': 'stage_adequate', 'required_by': None,
                'responsible_version': 'rv-proposal-1', 'verification_stage': None}},
        ]}))

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-v14-rubric-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin-v14-rubric')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json('Review task', '{}', job_id='origin-v14-rubric',
                                      kind='research_reviewer', output_contract=contract)
        assert len(sent) == 2
        assert result['items']['rubric:dat-01']['verdict'] == 'partial'
        assert result['items']['rubric:dat-01']['reason'] == 'Missing data validation detail.'
        assert result['items']['rubric:dat-01']['rubric']['level'] == 'major_gap'
        op_id = client.last_call_id
        money = RuntimeService(db.conn).budget()
        receipt = consumed_output_receipt(db.conn, op_id)
        assert receipt['metadata']['schema_recovery'] == shape.CONSTRAINT_PROTOCOL
        assert client.resume_operation(op_id, job_id='origin-v14-rubric') == result
        assert len(sent) == 2 and RuntimeService(db.conn).budget() == money


def test_v14_scalar_ref_contains_narrowing_recovers_in_one_slot_and_replays(db, monkeypatch):
    """Reproduces v23 Seat 3 MiniMax: a list failing contains: {$ref: #/$defs/enum_source} narrows
    the append slot to the exact required subset instead of the wider items enum."""
    from edara.framework.execution.output_contract import OutputContract
    all_ids = [f'ev-corpus-{i:02d}' for i in range(20)]
    source_ids = ['ev-corpus-03', 'ev-corpus-07', 'ev-corpus-12']
    schema = {
        'type': 'object',
        'properties': {'items': {'type': 'object', 'properties': {
            'source:s1:counterevidence': {'$ref': '#/$defs/criterion_source'},
        }, 'required': ['source:s1:counterevidence'], 'additionalProperties': False}},
        'required': ['items'],
        'additionalProperties': False,
        '$defs': {
            'enum_all': {'enum': all_ids},
            'enum_source': {'enum': source_ids},
            'criterion_source': {
                'type': 'object',
                'properties': {
                    'verdict': {'enum': ['pass', 'partial']},
                    'reason': {'type': 'string', 'minLength': 1},
                    'evidence_ids': {'type': 'array', 'items': {'$ref': '#/$defs/enum_all'}, 'minItems': 0},
                    'required_changes': {'type': 'array', 'items': {'type': 'string', 'minLength': 1}, 'minItems': 0},
                },
                'required': ['verdict', 'reason', 'evidence_ids', 'required_changes'],
                'additionalProperties': False,
                'allOf': [{
                    'if': {'properties': {'verdict': {'const': 'pass'}}},
                    'then': {'properties': {
                        'evidence_ids': {'contains': {'$ref': '#/$defs/enum_source'}, 'minItems': 1},
                        'required_changes': {'maxItems': 0},
                    }},
                }],
            },
        },
    }
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='fixture-review/v1')
    raw = {'items': {'source:s1:counterevidence': {
        'verdict': 'pass', 'reason': 'Addressed counterevidence.',
        'evidence_ids': ['ev-corpus-00', 'ev-corpus-01'], 'required_changes': [],
    }}}

    # Legacy specification preserves full 20-ID enum for historical v10 replay; v14 narrows to 3 IDs.
    legacy_specs = shape.specification(raw, contract, narrow_constraints=False)
    assert legacy_specs[0]['schema'] == {'enum': all_ids}
    proto, narrow_specs = shape._choose_protocol(raw, contract)
    assert proto == shape.CONSTRAINT_PROTOCOL
    assert [s['field'] for s in narrow_specs] == ['/items/source:s1:counterevidence/evidence_ids/2']
    assert narrow_specs[0]['schema'] == {'enum': source_ids}

    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(deepcopy(packet))
        if packet.get('mode') != 'schema_repair':
            return _raw(prepared, content=json.dumps(raw))
        assert packet['protocol'] == shape.CONSTRAINT_PROTOCOL
        assert packet['repair_specification'][0]['schema'] == {'enum': source_ids}
        return _raw(prepared, content=json.dumps({'repairs': [
            {'field': '/items/source:s1:counterevidence/evidence_ids/2', 'operation': 'set', 'value': 'ev-corpus-07'}
        ]}))

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-v14-contains-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='fixture', budget_microusd=200_000):
        review_job(db, 'origin-v14-contains')
        client = LiveModelClient(db, _profile(), budget_microusd=200_000)
        result = client.complete_json('Review task', '{}', job_id='origin-v14-contains',
                                      kind='research_reviewer', output_contract=contract)
        assert len(sent) == 2
        assert result['items']['source:s1:counterevidence']['evidence_ids'] == ['ev-corpus-00', 'ev-corpus-01', 'ev-corpus-07']
        assert result['items']['source:s1:counterevidence']['verdict'] == 'pass'
        op_id = client.last_call_id
        money = RuntimeService(db.conn).budget()
        receipt = consumed_output_receipt(db.conn, op_id)
        assert receipt['metadata']['schema_recovery'] == shape.CONSTRAINT_PROTOCOL
        assert client.resume_operation(op_id, job_id='origin-v14-contains') == result
        assert len(sent) == 2 and RuntimeService(db.conn).budget() == money


def test_v14_guards_missing_or_invalid_discriminator_nested_future_and_object_contains():
    """Conditional narrowing must never vacuously fire on missing/invalid discriminators, must
    never leak array element 0 into appended elements, and must hoist repeated large v14 schemas."""
    from edara.framework.execution.output_contract import OutputContract

    # Guard A: invalid or missing verdict must not falsely lock rubric via else-branch.
    contract_basic = _rubric_conditional_contract(supports_future=False)
    bad_verdict = {'items': {
        'rubric:dat-01': {'verdict': 'bogus', 'reason': 'Check.', 'required_changes': ['Fix.']},
        'rubric:prb-01': {'verdict': 'pass', 'reason': 'Ok.', 'required_changes': [],
                          'rubric': {'applicability': 'current', 'level': 'stage_adequate', 'required_by': None,
                                     'responsible_version': 'rv-proposal-1', 'verification_stage': None}},
    }}
    proto_a, specs_a = shape._choose_protocol(bad_verdict, contract_basic)
    assert proto_a == shape.PROTOCOL
    rubric_a = {s['field']: s['schema'] for s in specs_a}['/items/rubric:dat-01/rubric']
    assert len(rubric_a['properties']['level']['enum']) == 4

    # Guard B: supports_future=True with missing rubric on partial must NOT vacuously fire nested
    # applicability==current or applicability==future branches, while present applicability==current DOES narrow.
    contract_future = _rubric_conditional_contract(supports_future=True)
    missing_future = {'items': {
        'rubric:dat-01': {'verdict': 'partial', 'reason': 'Gap.', 'required_changes': ['Fix.']},
        'rubric:prb-01': {'verdict': 'pass', 'reason': 'Ok.', 'required_changes': [],
                          'rubric': {'applicability': 'current', 'level': 'stage_adequate', 'required_by': None,
                                     'responsible_version': 'rv-proposal-1', 'verification_stage': None}},
    }}
    proto_b1, specs_b1 = shape._choose_protocol(missing_future, contract_future)
    assert proto_b1 == shape.PROTOCOL
    assert len(specs_b1[0]['schema']['properties']['level']['enum']) == 5

    present_future = deepcopy(missing_future)
    present_future['items']['rubric:dat-01']['rubric'] = {
        'applicability': 'current', 'level': 'pending', 'required_by': None,
        'responsible_version': 'rv-proposal-1', 'verification_stage': None,
    }
    proto_b2, specs_b2 = shape._choose_protocol(present_future, contract_future)
    assert proto_b2 == shape.CONSTRAINT_PROTOCOL
    b2_map = {s['field']: s['schema'] for s in specs_b2}
    assert b2_map['/items/rubric:dat-01/rubric/level'] == {'enum': ['not_met', 'major_gap']}
    assert b2_map['/items/rubric:dat-01/rubric/required_by'] == {'const': 'proposal_to_plan_design'}
    assert b2_map['/items/rubric:dat-01/rubric/verification_stage'] == {'const': 'design'}

    # Guard C: multiple unconditional object `contains` on an array must stay distinct and never leak element 0.
    arr_schema = {
        'type': 'object',
        'properties': {'rows': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {'candidate_ref': {'enum': ['c1', 'c2', 'c3']}, 'mode': {'enum': ['a', 'b']}},
                'required': ['candidate_ref', 'mode'],
                'additionalProperties': False,
                'allOf': [{'if': {'properties': {'mode': {'const': 'a'}}},
                           'then': {'properties': {'candidate_ref': {'const': 'c1'}}}}],
            },
            'allOf': [
                {'contains': {'properties': {'candidate_ref': {'const': 'c2'}}, 'required': ['candidate_ref'], 'additionalProperties': True}},
                {'contains': {'properties': {'candidate_ref': {'const': 'c3'}}, 'required': ['candidate_ref'], 'additionalProperties': True}},
            ],
        }},
        'required': ['rows'],
        'additionalProperties': False,
    }
    arr_contract = OutputContract(role='research_reviewer', schema=arr_schema, semantic_validator='fixture/v1')
    arr_raw = {'rows': [{'candidate_ref': 'c1', 'mode': 'a'}]}
    proto_c, specs_c = shape._choose_protocol(arr_raw, arr_contract)
    assert proto_c == shape.PROTOCOL
    assert [s['schema']['properties']['candidate_ref'] for s in specs_c] == [{'const': 'c2'}, {'const': 'c3'}]

    # Guard D: v14 also hoists repeated large narrowed schemas into $defs when savings >= 4096.
    big_subset = [f'ev-large-subset-{i:03d}' for i in range(120)]
    big_all = [*big_subset, *[f'ev-extra-{i:03d}' for i in range(40)]]
    crit = {
        'type': 'object',
        'properties': {
            'verdict': {'enum': ['pass', 'partial']},
            'evidence_ids': {'type': 'array', 'items': {'$ref': '#/$defs/all'}, 'minItems': 0},
        },
        'required': ['verdict', 'evidence_ids'],
        'additionalProperties': False,
        'allOf': [{'if': {'properties': {'verdict': {'const': 'pass'}}},
                   'then': {'properties': {'evidence_ids': {'contains': {'$ref': '#/$defs/sub'}, 'minItems': 1}}}}],
    }
    big_schema = {
        'type': 'object',
        'properties': {'items': {'type': 'object', 'properties': {f'c{i}': {'$ref': '#/$defs/crit'} for i in range(4)},
                                 'required': [f'c{i}' for i in range(4)], 'additionalProperties': False}},
        'required': ['items'], 'additionalProperties': False,
        '$defs': {'all': {'enum': big_all}, 'sub': {'enum': big_subset}, 'crit': crit},
    }
    big_contract = OutputContract(role='research_reviewer', schema=big_schema, semantic_validator='fixture/v1')
    big_raw = {'items': {f'c{i}': {'verdict': 'pass', 'evidence_ids': ['ev-extra-000']} for i in range(4)}}
    origin = {'operation_id': 'op-big', 'request': {'system': 's', 'user': '{}'}}
    proof = {'raw_id': 'raw-1', 'result': big_raw}
    mat = shape.repair_material(origin, big_contract, proof, big_raw, 1, protocol=shape.CONSTRAINT_PROTOCOL)
    assert any(k.startswith('repair_value_') for k in mat['output_schema']['$defs'])
    assert all('$ref' in s['schema'] for s in mat['repair_specification'])
    OutputContract(role='output_correction', schema=mat['output_schema'], semantic_validator='schema-fields/v1')
