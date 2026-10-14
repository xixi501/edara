"""Reject networking while preserving Windows asyncio's socketpair self-pipe."""
from __future__ import annotations

import socket
import threading
from contextlib import contextmanager


_allowed = set()
_allow_lock = threading.RLock()


@contextmanager
def allow_fixture_endpoint(host: str, port: int):
    """Allow only an explicitly started test fixture; all other sockets stay blocked."""
    if host not in {"127.0.0.1", "::1"} or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("A precise loopback fixture endpoint is required")
    address = (host, port)
    with _allow_lock:
        if address in _allowed:
            raise ValueError("Fixture allowance is already active")
        _allowed.add(address)
    try:
        yield
    finally:
        with _allow_lock:
            _allowed.remove(address)


def install_network_guard(monkeypatch=None):
    original_pair = socket.socketpair
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_connection = socket.create_connection
    scope = threading.local()

    def permitted(address):
        if not isinstance(address, tuple) or len(address) not in {2, 4}:
            return False
        with _allow_lock:
            if address[:2] in _allowed:
                return True
        return (getattr(scope, "constructing_pair", False)
                and address[0] in {"127.0.0.1", "::1"})

    def connect(sock, address):
        if permitted(address):
            return original_connect(sock, address)
        raise AssertionError("framework acceptance attempted network access")

    def connect_ex(sock, address):
        if permitted(address):
            return original_connect_ex(sock, address)
        raise AssertionError("framework acceptance attempted network access")

    def create_connection(*args, **kwargs):
        address = args[0] if args else kwargs.get("address")
        if permitted(address):
            return original_connection(*args, **kwargs)
        raise AssertionError("framework acceptance attempted network access")

    def socketpair(*args, **kwargs):
        previous = getattr(scope, "constructing_pair", False)
        scope.constructing_pair = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            scope.constructing_pair = previous

    def replace(target, name, value):
        if monkeypatch is None:
            setattr(target, name, value)
        else:
            monkeypatch.setattr(target, name, value)

    replace(socket.socket, "connect", connect)
    replace(socket.socket, "connect_ex", connect_ex)
    replace(socket, "create_connection", create_connection)
    replace(socket, "socketpair", socketpair)
