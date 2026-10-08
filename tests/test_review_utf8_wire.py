import json
from types import SimpleNamespace
import pytest
from budget_fixture import BASE_URL, MODEL, _policy
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient
from edara.llm.request_wire import ASCII_JSON, UTF8_JSON, encode_request_payload
from edara.agent import review_cycle as cycle
from edara.agent.store_v2 import StateStoreError


def test_actual_client_wire_and_reservation_are_identical_json(tmp_path, monkeypatch):
    from edara.llm import transfer_diagnostics
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'receipt.json')
    monkeypatch.setattr(LLMClient, '_budget_ledger', ledger)
    captured = []
    response = dict(model=MODEL, choices=[dict(finish_reason='stop', message=dict(content='{}'))],
                    usage=dict(prompt_tokens=5, completion_tokens=7, total_tokens=12))
    def read_response(opener, request, **kwargs):
        captured.append(request.data)
        return json.dumps(response).encode()
    monkeypatch.setattr(transfer_diagnostics, 'read_response', read_response)
    client = LLMClient(BASE_URL, 'fake-key', MODEL, max_tokens=32, max_retries=0)
    monkeypatch.setattr(client, '_open_live', lambda *a, **k: pytest.fail('No network allowed'))
    messages = [dict(role='user', content='科学原文：反证、单位、😀、"引号"\n\\路径')]
    assert client.request_wire_encoding == ASCII_JSON
    for encoding in (ASCII_JSON, UTF8_JSON):
        client.request_wire_encoding = encoding
        assert client.chat(messages).content == '{}'
        attempt = ledger.receipt()['attempts'][-1]
        assert attempt['input_token_upper_bound'] == len(captured[-1]) + 1024
        assert attempt['status'] == 'completed'
    assert json.loads(captured[0]) == json.loads(captured[1])
    assert json.loads(captured[1])['messages'] == messages
    assert 'request_wire_encoding' not in json.loads(captured[1])
    assert len(captured[1]) < len(captured[0])
    assert captured[0] == json.dumps(json.loads(captured[0])).encode()
    client.request_wire_encoding = 'unknown'
    with pytest.raises(ValueError): client.chat(messages)
    assert len(captured) == len(ledger.receipt()['attempts']) == 2


def test_round_encoding_is_version_bound():
    assert cycle.round_wire_encoding(dict(schema_version=cycle.ROUND_SCHEMA)) == ASCII_JSON
    assert cycle.round_wire_encoding(dict(schema_version=cycle.UTF8_ROUND_SCHEMA,
        request_wire_encoding=UTF8_JSON)) == UTF8_JSON
    for row in (dict(schema_version=cycle.UTF8_ROUND_SCHEMA),
                dict(schema_version=cycle.UTF8_ROUND_SCHEMA, request_wire_encoding=ASCII_JSON),
                dict(schema_version='edara.review-cycle-round/v99')):
        with pytest.raises(StateStoreError): cycle.round_wire_encoding(row)


def test_saved_reservation_uses_frozen_wire_and_restores_client(monkeypatch):
    from edara.agent.model_transport import JournalModelTransport
    payload = dict(messages=[dict(role='user', content='完整科学原文' * 100)])
    bound = len(encode_request_payload(payload, UTF8_JSON)) + 1024
    assert bound < len(encode_request_payload(payload, ASCII_JSON)) + 1024
    client = SimpleNamespace(billing_prompt_token_upper_bound=900, billing_completion_token_upper_bound=800,
        request_wire_encoding=ASCII_JSON, base_url='https://fixture', model='fixture',
        _build_payload=lambda *a, **k: payload)
    transport = object.__new__(JournalModelTransport)
    transport.client = client
    transport.journal = SimpleNamespace(store=SimpleNamespace(view=lambda: None))
    transport.ledger = SimpleNamespace(receipt=lambda: {'attempts': [dict(reservation_id='r',
        base_url=client.base_url, model=client.model, input_token_upper_bound=bound, output_token_limit=100)]})
    monkeypatch.setattr(cycle, 'for_operation', lambda *a: dict(input_bound=bound, request_wire_encoding=UTF8_JSON))
    recovery = SimpleNamespace(row=lambda: dict(reservation_id='r'))
    request = dict(operation_id='op', messages=[], parameters=dict(max_tokens=100, temperature=0, request_options={}))
    with pytest.raises(RuntimeError, match='after scope entry'):
        with transport._saved_billing_bounds(request, recovery):
            assert client.request_wire_encoding == UTF8_JSON
            assert client.billing_prompt_token_upper_bound == bound
            raise RuntimeError('after scope entry')
    assert (client.request_wire_encoding, client.billing_prompt_token_upper_bound,
            client.billing_completion_token_upper_bound) == (ASCII_JSON, 900, 800)


def test_legacy_round_codec_replays_without_new_field_and_rejects_relabeling():
    from copy import deepcopy
    from edara.agent.store_v2 import ObjectRef, StateRef, canonical_bytes
    ref = ObjectRef('fixture', 'fixture', 'fixture/v1', '1'*64, 1).as_dict()
    old = dict(schema_version=cycle.ROUND_SCHEMA, source_state_ref=StateRef('fixture', 1, '2'*64).as_dict(),
        invocation_id='inv', authorization_ref=ref, prepared_ref=ref, snapshot_ref=ref,
        frozen_inputs_sha256='3'*64, questions=[dict(question_id='goal')], dependencies={},
        input_bounds=dict(goal=3000, final=4000), money={}, budget_evidence_ref=ref)
    saved = canonical_bytes(old)
    codec = next(c for c in cycle.CODECS if c.schema == cycle.ROUND_SCHEMA)
    assert canonical_bytes(codec.validate(json.loads(saved))) == saved
    changed = deepcopy(old); changed['request_wire_encoding'] = UTF8_JSON
    with pytest.raises(StateStoreError, match='fields differ'): cycle.validate_round(changed)
    changed['schema_version'] = cycle.UTF8_ROUND_SCHEMA
    assert cycle.validate_round(changed) == changed
    del changed['request_wire_encoding']
    with pytest.raises(StateStoreError, match='encoding differs'): cycle.validate_round(changed)
