"""Only structurally impossible empty placeholders can lose duplicate ownership."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract
from tests.framework.test_json_recovery_operations import capture, db


SCHEMA = {'type': 'object', 'properties': {'verdict': {'type': 'string', 'enum': ['needs_more']},
    'limitations': {'type': 'array', 'items': {'type': 'string'}}},
    'required': ['verdict', 'limitations'], 'additionalProperties': False}
TEXT = '{"verdict":"needs_more","limitations":"","limitations":["Keep the unresolved scope"]}'


def recover(text, schema=SCHEMA):
    from edara.framework.execution.json_syntax import recover_empty_members
    return recover_empty_members(text, schema)


@pytest.mark.parametrize('text', [TEXT, TEXT.replace('"limitations":"",', '').replace(']}', '],"limitations":""}'),
    TEXT.replace('"limitations":""', '"limitations":null')])
def test_empty_duplicate_order_never_selects_the_value(text):
    value = recover(text)
    assert value['result'] == {'verdict': 'needs_more', 'limitations': ['Keep the unresolved scope']}
    assert value['proof']['rule_version'] == 'json-empty-members/v1'
    assert value['proof']['duplicate_members'][0]['path'] == ['limitations']
    assert value['proof']['value_constraints_used'] is False


@pytest.mark.parametrize('text', [
    TEXT.replace('"limitations":""', '"limitations":[]'),
    TEXT.replace('"limitations":""', '"limitations":{}'),
    TEXT.replace('"limitations":""', '"limitations":false'),
    TEXT.replace('"limitations":""', '"limitations":0'),
    TEXT.replace('"limitations":""', '"limitations":["A conflicting qualification"]'),
    TEXT.replace('"verdict":"needs_more"', '"verdict":"","verdict":"needs_more"'),
    TEXT.replace('"verdict":"needs_more"', '"verdict":"sufficient","verdict":"needs_more"'),
    TEXT[:-1], TEXT + ' trailing', TEXT.replace('"limitations":""', '"limitations":NaN'),
])
def test_conflicts_and_compatible_empty_values_remain_rejected(text):
    with pytest.raises(FrameworkError):
        recover(text)


def test_nullable_field_cannot_discard_explicit_null():
    schema = {**SCHEMA, 'properties': {**SCHEMA['properties'], 'limitations': {'type': ['array', 'null']}}}
    with pytest.raises(FrameworkError):
        recover(TEXT.replace('"limitations":""', '"limitations":null'), schema)


def test_unknown_members_do_not_acquire_container_meaning():
    with pytest.raises(FrameworkError):
        recover(TEXT.replace('limitations', 'foreign_limits'))


def test_collection_identity_constraints_do_not_choose_duplicate_content():
    schema = {'type':'object', 'properties':{'items':{'type':'array',
        'items':{'type':'object','properties':{'id':{'type':'string'}},'required':['id']},
        'allOf':[{'contains':{'properties':{'id':{'const':'allowed'}},'required':['id']}}],
        'unevaluatedProperties':False}},'required':['items']}
    value = recover('{"items":"","items":[{"id":"foreign"}]}', schema)
    assert value['result']['items'][0]['id'] == 'foreign'  # Full contract must reject this later.
    with pytest.raises(FrameworkError):
        recover('{"items":[{"id":"foreign"}],"items":[{"id":"allowed"}]}', schema)


def test_scalar_null_conflicts_never_acquire_a_vote():
    for value, kind in [('true','boolean'), ('1','number'), ('"sufficient"','string')]:
        with pytest.raises(FrameworkError):
            recover('{"vote":null,"vote":'+value+'}',
                    {'type':'object','properties':{'vote':{'type':kind}},'required':['vote']})


def test_full_scalar_validation_still_follows_structural_recovery(db, monkeypatch):
    from edara.framework.execution.output_contract import OutputIssue
    contract = OutputContract(role='fixture', schema=SCHEMA, semantic_validator='fixture/v1')
    call, sent, result, error = capture(db, monkeypatch, content=TEXT.replace('needs_more', 'sufficient'), contract=contract)
    assert isinstance(error, OutputIssue) and result is None and len(sent) == 1


def test_normal_client_preserves_failed_parse_and_recovers_once(db, monkeypatch):
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.output import processed_receipt
    contract = OutputContract(role='fixture', schema=SCHEMA, semantic_validator='fixture/v1')
    call, sent, result, error = capture(db, monkeypatch, content=TEXT, contract=contract)
    assert error is None and result == {'verdict': 'needs_more', 'limitations': ['Keep the unresolved scope']}
    original = OperationService(db.conn).get(call)
    assert original['original_processing']['status'] == 'invalid'
    assert original['processing']['processor_version'] == 'model-json-empty-members/v1'
    before = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing')]
    assert processed_receipt(db.conn, call)['result'] == result
    assert before == [dict(r) for r in db.fetchall('SELECT * FROM execution_processing')]
    assert len(sent) == len(original['attempts']) == 1
