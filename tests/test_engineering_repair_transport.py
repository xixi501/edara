import base64
import copy
import json
from types import SimpleNamespace

import pytest

from edara.agent.model_transport import (
    DELIVERY_SCHEMA, TIMED_DELIVERY_SCHEMA, activity_milliseconds, read_provider_delivery,
)
from edara.agent.store_v2 import ObjectRef, StateStoreError


def delivery(elapsed=2317):
    response = dict(model='fixture-model', choices=[dict(finish_reason='stop',
        message=dict(content='{"valid":true}'))], usage=dict(prompt_tokens=7, completion_tokens=3, total_tokens=10))
    return dict(schema_version=TIMED_DELIVERY_SCHEMA, provider_response_base64=base64.b64encode(
        json.dumps(response).encode()).decode(), budget_attempt=None, transfer_elapsed_milliseconds=elapsed)


@pytest.mark.parametrize('elapsed', [-1, True, 1.2, None])
def test_delivery_rejects_unverifiable_activity(elapsed):
    with pytest.raises(StateStoreError, match='valid delivery'):
        read_provider_delivery(json.dumps(delivery(elapsed)).encode(), model_id='fixture-model',
            usage=dict(input_tokens=7, output_tokens=3, total_tokens=10))


def test_timed_delivery_preserves_provider_usage_and_legacy_bytes():
    value = delivery()
    response, attempt = read_provider_delivery(json.dumps(value).encode(), model_id='fixture-model',
        usage=dict(input_tokens=7, output_tokens=3, total_tokens=10))
    assert response['usage']['total_tokens'] == 10 and attempt is None
    legacy = copy.deepcopy(value)
    legacy['schema_version'] = DELIVERY_SCHEMA
    del legacy['transfer_elapsed_milliseconds']
    assert read_provider_delivery(json.dumps(legacy).encode(), model_id='fixture-model',
        usage=dict(input_tokens=7, output_tokens=3, total_tokens=10))[0] == response


def test_activity_unknown_is_not_zero_and_replay_reads_frozen_delivery():
    reference = ObjectRef('fixture-run', 'model_response', 'fixture/response', 'a'*64, 1)
    request = ObjectRef('fixture-run', 'model_request', 'fixture/request', 'b'*64, 1)
    call = dict(phase='dispatched', response_ref=None, request_ref=request.as_dict(),
        usage=dict(input_tokens=7, output_tokens=3, total_tokens=10))
    view = SimpleNamespace(get=lambda collection, key: call if collection == 'model_calls' else None,
        read_blob=lambda ref: json.dumps(delivery()).encode(),
        read_object=lambda ref: dict(model_identity=dict(model_id='fixture-model')))
    assert activity_milliseconds(view, 'fixture-call') is None
    call['phase'] = 'prepared'
    assert activity_milliseconds(view, 'fixture-call') == 0
    call.update(phase='received', response_ref=reference.as_dict())
    assert activity_milliseconds(view, 'fixture-call') == 2317
    view.read_blob = lambda ref: json.dumps(dict(schema_version=DELIVERY_SCHEMA,
        provider_response_base64=delivery()['provider_response_base64'], budget_attempt=None)).encode()
    assert activity_milliseconds(view, 'fixture-call') is None
