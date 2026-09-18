"""Defer the first interrupt until the current external response is durable."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import signal

from .store_v2 import StateStoreError


class PauseRequested(StateStoreError):
    pass


_requested = ContextVar('edara_pause_requested', default=lambda: False)


def check_pause():
    if _requested.get()():
        raise PauseRequested('Stop scheduling new requests after the current response is saved.')


@contextmanager
def interrupt_scope():
    requested = False

    def handle(signum, frame):
        nonlocal requested
        if requested:
            raise KeyboardInterrupt
        requested = True

    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, handle)
    token = _requested.set(lambda: requested)
    try:
        yield lambda: requested
    finally:
        _requested.reset(token)
        signal.signal(signal.SIGINT, previous)
