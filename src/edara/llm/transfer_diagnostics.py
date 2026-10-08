"""Observe HTTP transfers without treating interrupted bytes as a model answer."""
from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error


SAFE_HEADERS = ('content-type', 'content-length', 'transfer-encoding', 'date',
                'server', 'x-request-id', 'request-id', 'cf-ray')


class ProviderStreamError(OSError):
    """The provider explicitly ended a generation with a transient error."""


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


def check_stream_error(raw):
    code = transient_stream_error(raw)
    if code is not None:
        raise ProviderStreamError('Provider ended the generation with error '+code)


def read_response(open_response, request, *, timeout, observer=None, connection_trace=None, check_body=None):
    started = time.monotonic()
    diagnostic = dict(schema_version='edara.model-transfer/v1', phase='open',
        timeout_seconds=timeout, request_sha256=hashlib.sha256(request.data).hexdigest(),
        http_status=None, response_headers={}, headers_elapsed_seconds=None)
    chunks = []
    deadline = started + timeout
    if connection_trace is not None:
        connection_trace.transfer_deadline = deadline

    def remaining(response=None):
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError('Provider request exceeded its total response deadline.')
        # urllib's socket timeout otherwise restarts on every read. Bound the
        # next blocking read by the remaining time of the whole transfer.
        stream = response
        for name in ('fp', 'raw', '_sock'):
            if stream is None:
                break
            stream = getattr(stream, name, None)
        if stream is not None and hasattr(stream, 'settimeout'):
            stream.settimeout(seconds)
        return seconds

    def connection_details():
        if connection_trace is not None:
            diagnostic.update(schema_version='edara.model-transfer/v2',
                connection_attempts=connection_trace.attempts,
                model_request_write_started=connection_trace.request_write_started if connection_trace.attempts else None)
            if diagnostic['phase'] == 'open':
                diagnostic['phase'] = connection_trace.phase
    try:
        remaining()
        with open_response() as response:
            remaining(response)
            diagnostic.update(phase='body', http_status=getattr(response, 'status', None),
                headers_elapsed_seconds=time.monotonic()-started)
            headers = getattr(response, 'headers', {})
            diagnostic['response_headers'] = {name: headers.get(name) for name in SAFE_HEADERS
                                               if headers.get(name) is not None}
            # read1 preserves already received chunks if a later socket read
            # times out. File-like test adapters may only expose read().
            if hasattr(response, 'read1'):
                while True:
                    remaining(response)
                    chunk = response.read1(65536)
                    if chunk:
                        chunks.append(chunk)
                    remaining(response)
                    if not chunk:
                        break
                remaining_bytes = getattr(response, 'length', None)
                if remaining_bytes is not None and remaining_bytes > 0:
                    raise http.client.IncompleteRead(b'', remaining_bytes)
            else:
                remaining(response)
                chunks.append(response.read())
                remaining(response)
            if check_body is not None:
                check_body(b''.join(chunks))
    except (OSError, urllib.error.URLError, http.client.HTTPException) as error:
        partial = getattr(error, 'partial', b'')
        if isinstance(partial, bytes):
            chunks.append(partial)
        chain, current, seen = [], error, set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            chain.append(dict(type=type(current).__name__, errno=getattr(current, 'errno', None)))
            current = current.__cause__ or (getattr(current, 'reason', None)
                        if isinstance(getattr(current, 'reason', None), BaseException) else None)
        if isinstance(error, urllib.error.HTTPError):
            diagnostic['http_status'] = error.code
            diagnostic['response_headers'] = {name: error.headers.get(name) for name in SAFE_HEADERS
                                               if error.headers and error.headers.get(name) is not None}
        body = b''.join(chunks)
        diagnostic.update(status='interrupted', elapsed_seconds=time.monotonic()-started,
            errors=chain, received_bytes=len(body), received_sha256=hashlib.sha256(body).hexdigest())
        connection_details()
        if observer is not None:
            observer(diagnostic, body)
        raise
    body = b''.join(chunks)
    diagnostic.update(status='complete', elapsed_seconds=time.monotonic()-started,
        errors=[], received_bytes=len(body), received_sha256=hashlib.sha256(body).hexdigest())
    connection_details()
    if observer is not None:
        observer(diagnostic, None)
    return body
