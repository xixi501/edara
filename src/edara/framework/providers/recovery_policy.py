"""Bounded model-transfer recovery rules, independent of the retired runtime."""
from __future__ import annotations

import base64
import json

from ..domain.contracts import FrameworkError


POLICY_SCHEMA = 'edara.agent-model-recovery-policy/v1'
POLICY_SCHEMA_V2 = 'edara.agent-model-recovery-policy/v2'
AUTOMATIC_POLICY = dict(schema_version=POLICY_SCHEMA_V2, retry_delays_seconds=[5, 30])


def validate_policy(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'retry_delays_seconds'}
            or value['schema_version'] not in {POLICY_SCHEMA, POLICY_SCHEMA_V2}
            or not isinstance(value['retry_delays_seconds'], list)
            or not 1 <= len(value['retry_delays_seconds']) <= 3
            or any(type(n) is not int or not 1 <= n <= 300 for n in value['retry_delays_seconds'])):
        raise FrameworkError('invalid_model_recovery_policy', 'Model recovery requires explicit bounded retry delays.')
    if value['schema_version'] == POLICY_SCHEMA_V2 and value['retry_delays_seconds'] != [5, 30]:
        raise FrameworkError('invalid_model_recovery_policy', 'Automatic recovery permits exactly two replacements at 5 and 30 seconds.')
    return value


def transient_stream_error(raw):
    """Recognize a terminal provider error, never generated answer text."""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines or any(line.startswith(b'data:') and line[5:].strip() == b'[DONE]' for line in lines):
        return None
    last = lines[-1]
    if last.startswith(b'data:'):
        last = last[5:].strip()
    try:
        value = json.loads(last)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(value, dict) or set(value) != {'error'} or not isinstance(value['error'], dict):
        return None
    code = value['error'].get('code')
    return str(code) if str(code) in {'500', '502', '503', '504'} else None


def retryable(value):
    if value.get('transport_closed') is False:
        return False
    if value.get('status') == 'unknown':
        return (
            value.get('phase') == 'unknown'
            and value.get('model_request_write_started') is True
            and not value.get('partial_response_base64')
            and value.get('received_bytes') == 0
        )
    # A terminal 5xx generation error can use the same bounded replacement;
    # HTTP rejections, certificate/config errors and scientific output cannot.
    errors = value.get('errors', [])
    if errors and all(e.get('type') == 'ProviderStreamError' for e in errors):
        return (value.get('http_status') == 200 and value.get('phase') == 'body'
                and transient_stream_error(base64.b64decode(value['partial_response_base64'], validate=True)) is not None)
    return (value.get('http_status') in (None, 200) and value.get('phase') in {'request_write', 'response_headers', 'body'}
            and bool(errors) and all(e.get('type') in {
                'ConnectionResetError', 'ConnectionAbortedError', 'BrokenPipeError',
                'TimeoutError', 'IncompleteRead', 'RemoteDisconnected', 'SSLEOFError'} for e in errors))
