"""Only the stdlib socketpair construction scope can open local IPC sockets."""
import asyncio
import socket

import pytest


def test_socketpair_and_asyncio_work_but_localhost_networking_stays_blocked():
    left, right = socket.socketpair()
    try:
        left.sendall(b"internal self-pipe")
        assert right.recv(64) == b"internal self-pipe"
    finally:
        left.close()
        right.close()

    async def value():
        return 7
    assert asyncio.run(value()) == 7
    for address in (("127.0.0.1", 9), ("localhost", 9), ("203.0.113.1", 443)):
        with socket.socket() as sock:
            with pytest.raises(AssertionError, match="network access"):
                sock.connect(address)
            with pytest.raises(AssertionError, match="network access"):
                sock.connect_ex(address)
        with pytest.raises(AssertionError, match="network access"):
            socket.create_connection(address)
