"""Preserve the extracted recovery policy's bounded transport classification."""
import base64
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers.recovery_policy import (
    AUTOMATIC_POLICY, POLICY_SCHEMA, POLICY_SCHEMA_V2,
    retryable, transient_stream_error, validate_policy,
)


def test_policy_keeps_manual_bounds_and_fixed_automatic_delays():
    manual = dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[1, 300, 5])
    automatic = deepcopy(AUTOMATIC_POLICY)
    assert validate_policy(manual) is manual
    assert validate_policy(automatic) is automatic
    assert automatic == dict(schema_version=POLICY_SCHEMA_V2, retry_delays_seconds=[5, 30])


@pytest.mark.parametrize('delays', [[], [5], [5, 30, 30], [1, 2], [True, 30], [5.0, 30]])
def test_automatic_policy_rejects_changed_or_unbounded_delays(delays):
    with pytest.raises(FrameworkError) as error:
        validate_policy(dict(AUTOMATIC_POLICY, retry_delays_seconds=delays))
    assert error.value.code == 'invalid_model_recovery_policy'


@pytest.mark.parametrize('value', [None, {},
    dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[0]),
    dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[301]),
    dict(schema_version=POLICY_SCHEMA, retry_delays_seconds=[1, 2, 3, 4]),
    dict(schema_version='unrecognized', retry_delays_seconds=[5, 30]),
    dict(AUTOMATIC_POLICY, extra=True),
])
def test_policy_requires_exact_supported_shape(value):
    with pytest.raises(FrameworkError) as error:
        validate_policy(value)
    assert error.value.code == 'invalid_model_recovery_policy'


@pytest.mark.parametrize('changed', [None, {'phase': 'body'},
    {'model_request_write_started': False}, {'model_request_write_started': None},
    {'partial_response_base64': 'YQ=='}, {'received_bytes': 1},
])
def test_unknown_requires_original_dispatch_and_empty_capture(changed):
    value = dict(status='unknown', phase='unknown', model_request_write_started=True,
                 partial_response_base64='', received_bytes=0)
    value.update(changed or {})
    before = deepcopy(value)
    assert retryable(value) is (changed is None)
    assert value == before


@pytest.mark.parametrize('error,status,phase,expected', [
    ('ConnectionResetError', 200, 'body', True),
    ('TimeoutError', None, 'response_headers', True),
    ('BrokenPipeError', None, 'request_write', True),
    ('SSLCertVerificationError', None, 'body', False),
    ('HTTPError', 429, 'body', False),
    ('HTTPError', 401, 'body', False),
    ('ConnectionResetError', 503, 'body', False),
    ('ConnectionResetError', None, 'connect', False),
    ('ValueError', 200, 'body', False),
])
def test_transport_failures_do_not_make_rejections_retryable(error, status, phase, expected):
    assert retryable(dict(errors=[dict(type=error)], http_status=status, phase=phase)) is expected


@pytest.mark.parametrize('prefix', [b'', b'data: '])
@pytest.mark.parametrize('code', ['500', '502', '503', '504'])
def test_terminal_stream_error_recognizes_only_eligible_provider_failure(prefix, code):
    raw = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
    raw += prefix + ('{"error":{"code":"' + code + '"}}\n').encode()
    assert transient_stream_error(raw) == code
    value = dict(errors=[dict(type='ProviderStreamError')], http_status=200, phase='body',
                 partial_response_base64=base64.b64encode(raw).decode())
    assert retryable(value)
    assert not retryable(dict(value, http_status=503))
    assert not retryable(dict(value, phase='response_headers'))


@pytest.mark.parametrize('raw', [b'', b'{"error":{"code":"401"}}',
    b'{"error":{"code":"429"}}', b'not JSON',
    b'data: {"choices":[{"delta":{"content":"scientific rejection"}}]}',
    b'data: [DONE]\n{"error":{"code":"500"}}',
    b'data:[DONE]\n{"error":{"code":"500"}}',
    b'{"error":{"code":"500"},"choices":[]}',
])
def test_stream_completion_and_scientific_output_are_not_transfer_failures(raw):
    assert transient_stream_error(raw) is None
    assert not retryable(dict(errors=[dict(type='ProviderStreamError')],
        http_status=200, phase='body', partial_response_base64=base64.b64encode(raw).decode()))
