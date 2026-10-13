"""Reject networking while preserving Windows asyncio's socketpair self-pipe."""
from __future__ import annotations

import socket
import threading


def install_network_guard(monkeypatch=None):
    original_pair = socket.socketpair
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    scope = threading.local()

    def permitted(address):
        return (getattr(scope, "constructing_pair", False)
                and isinstance(address, tuple) and len(address) in {2, 4}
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
