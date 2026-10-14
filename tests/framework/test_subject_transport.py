"""Actual wire bytes and persistent server counts across real process failures."""
from __future__ import annotations

import asyncio
import json
import queue
import socket
import sqlite3
import subprocess
import sys
import threading
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from edara.framework.providers.subject import (SubjectHistory, SubjectRequest,
                                               SubjectTransport, SubjectTransportError)
from offline_guard import allow_fixture_endpoint


class FixtureProcess:
    def __init__(self, root, mode="normal"):
        self.database = root / "receipts.sqlite"
        self.process = subprocess.Popen([sys.executable, "-m", "edara.framework.providers.subject_fixture",
                                         "--database", str(self.database), "--mode", mode],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.messages = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.endpoint = self.next_event()["endpoint"]
        self.port = urlsplit(self.endpoint).port

    def _read(self):
        for line in self.process.stdout:
            self.messages.put(json.loads(line))

    def next_event(self):
        return self.messages.get(timeout=15)

    def release(self, request_id):
        self.process.stdin.write(json.dumps({"action": "release", "request_id": request_id}) + "\n")
        self.process.stdin.flush()

    def counts(self):
        with sqlite3.connect(self.database) as db:
            return db.execute("SELECT COUNT(*), COALESCE(SUM(response_created),0) FROM receptions").fetchone()

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.write('{"action":"stop"}\n')
            self.process.stdin.flush()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()
        self.process.stderr.close()


@pytest.fixture
def server_factory(tmp_path):
    servers = []
    def create(mode="normal"):
        server = FixtureProcess(tmp_path / str(len(servers)), mode)
        servers.append(server)
        return server
    yield create
    for server in servers:
        server.close()


def request(**updates):
    value = dict(item_id="q1", prompt="Estimate the probability of rain given the stated weather.",
                 condition="baseline", repetition=0, subject="fixture", round=0, context=("Overcast.",), history=())
    value.update(updates)
    return SubjectRequest(**value)


def test_exact_wire_whitelist_and_no_server_dedup(server_factory, monkeypatch):
    server = server_factory()
    transport = SubjectTransport(server.endpoint)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    with allow_fixture_endpoint("127.0.0.1", server.port):
        first = asyncio.run(transport.send(request()))
        second = asyncio.run(transport.send(request()))
        with pytest.raises(AssertionError, match="network access"):
            socket.create_connection(("127.0.0.1", 1))
    assert first.status_code == 200 and first.diagnostic is None
    assert first.metering["cost_microusd"] == 20
    assert first.response_bytes == second.response_bytes
    assert server.counts() == (2, 2)
    with sqlite3.connect(server.database) as db:
        received = db.execute("SELECT body FROM receptions ORDER BY request_id").fetchall()
    assert received == [(transport.prepare(request()),), (transport.prepare(request()),)]
    assert set(json.loads(received[0][0])) == {"item_id", "prompt", "condition", "repetition", "subject", "round", "context", "history"}
    assert b"truth" not in received[0][0]
    with pytest.raises(AssertionError, match="network access"):
        socket.create_connection(("127.0.0.1", server.port))


@pytest.mark.parametrize("mode", ["disconnect", "exit"])
def test_received_but_response_unknown_never_retries_transport(server_factory, mode):
    server = server_factory(mode)
    with allow_fixture_endpoint("127.0.0.1", server.port):
        with pytest.raises(SubjectTransportError, match="outcome unknown"):
            asyncio.run(SubjectTransport(server.endpoint).send(request()))
    assert server.counts() == (1, 0)
    if mode == "exit":
        assert server.process.wait(timeout=10) == 73


def test_timeout_after_receipt_preserves_request_and_does_not_retry(server_factory):
    server = server_factory("barrier")
    async def exercise():
        task = asyncio.create_task(SubjectTransport(server.endpoint, timeout_seconds=.5).send(request()))
        received = await asyncio.to_thread(server.next_event)
        assert received == {"received": 1}
        with pytest.raises(SubjectTransportError, match="outcome unknown"):
            await task
    with allow_fixture_endpoint("127.0.0.1", server.port):
        asyncio.run(exercise())
    assert server.counts() == (1, 0)
    server.release(1)
    assert server.next_event() == {"result": 1}
    assert server.counts() == (1, 1)


@pytest.mark.parametrize("mode,diagnostic", [("malformed", "invalid_response_format"), ("redirect", "http_status_307")])
def test_raw_invalid_response_retained_without_retry_or_redirect(server_factory, mode, diagnostic):
    server = server_factory(mode)
    with allow_fixture_endpoint("127.0.0.1", server.port):
        response = asyncio.run(SubjectTransport(server.endpoint).send(request()))
    assert response.response_bytes
    assert response.diagnostic == diagnostic
    assert server.counts() == (1, 1)


def test_subject_schema_rejects_hidden_fields_and_other_condition_history():
    with pytest.raises(ValidationError):
        request(truth=.8)
    with pytest.raises(ValidationError):
        request(round=1, history=(SubjectHistory(item_id="q1", condition="private-arm", repetition=0,
                                                subject="fixture", round=0, response="0.8"),))
    with pytest.raises(ValidationError):
        request(round=0, history=(SubjectHistory(item_id="q1", condition="baseline", repetition=0,
                                                subject="fixture", round=0, response="0.8"),))


def test_raw_response_can_be_saved_before_any_interpretation(server_factory, monkeypatch):
    import edara.framework.providers.subject as provider
    server = server_factory("malformed")
    def forbid_decode(_response):
        raise AssertionError("raw transport must not interpret JSON")
    monkeypatch.setattr(provider, "decode_response", forbid_decode)
    with allow_fixture_endpoint("127.0.0.1", server.port):
        response = asyncio.run(SubjectTransport(server.endpoint).send_raw(request()))
    assert isinstance(response, provider.RawSubjectResponse)
    assert response.response_bytes == b"{broken response"
    assert not hasattr(response, "parsed")
    assert server.counts() == (1, 1)


@pytest.mark.parametrize("endpoint", ["https://127.0.0.1:8123/subject", "http://localhost:8123/subject",
                                      "http://example.com:8123/subject", "http://127.0.0.1/subject",
                                      "http://user:pass@127.0.0.1:8123/subject", "http://127.0.0.1:8123/other",
                                      "http://127.0.0.1:8123/subject?next=external"])
def test_only_explicit_exact_fixture_endpoint_is_accepted(endpoint):
    with pytest.raises(ValueError):
        SubjectTransport(endpoint)
