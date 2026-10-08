"""Defer the first interrupt until the current external response is durable."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import signal
import json
import uuid
from pathlib import Path

from .store_v2 import StateStoreError, _checked_path


class PauseRequested(StateStoreError):
    pass


_requested = ContextVar('edara_pause_requested', default=lambda: False)


def check_pause():
    if _requested.get()():
        raise PauseRequested('Stop scheduling new requests after the current response is saved.')


def request_pause(run_dir, *, run_id, reason):
    from edara.artifacts import atomic_write_json
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Pause requires a reason.')
    path = _checked_path(Path(run_dir) / 'control' / 'pause-request.json')
    value = dict(schema_version='edara.operator-pause/v1', request_id=uuid.uuid4().hex,
                 run_id=run_id, reason=reason.strip())
    atomic_write_json(path, value)
    return value


@contextmanager
def interrupt_scope(run_dir=None, *, run_id=None):
    requested = False
    path = None if run_dir is None else _checked_path(Path(run_dir) / 'control' / 'pause-request.json')
    observed = None

    def poll():
        nonlocal requested, observed
        if path is not None and path.exists():
            value = json.loads(_checked_path(path).read_bytes())
            if (set(value) != {'schema_version', 'request_id', 'run_id', 'reason'}
                    or value['schema_version'] != 'edara.operator-pause/v1'
                    or value['run_id'] != run_id or not value['request_id'] or not value['reason']):
                raise StateStoreError('Operator pause request is invalid.')
            acknowledged = _checked_path(path.with_name('pause-acknowledged.json'))
            prior = json.loads(acknowledged.read_bytes()) if acknowledged.exists() else {}
            if prior.get('request_id') != value['request_id']:
                observed = value['request_id']
                requested = True
        return requested

    def handle(signum, frame):
        nonlocal requested
        if requested:
            raise KeyboardInterrupt
        requested = True

    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, handle)
    token = _requested.set(poll)
    try:
        yield poll
    finally:
        _requested.reset(token)
        signal.signal(signal.SIGINT, previous)
        # A concurrent new pause is not consumed by an earlier request.
        if observed is not None:
            from edara.artifacts import atomic_write_json
            atomic_write_json(path.with_name('pause-acknowledged.json'),
                              dict(request_id=observed, run_id=run_id))
