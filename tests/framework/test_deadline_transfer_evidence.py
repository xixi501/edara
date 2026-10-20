"""Deadline cancellation captures closed HTTP transfers without a live network."""
import asyncio
import base64
import json
from copy import deepcopy
from threading import Event

import httpx
import pytest
from langchain_core.messages import HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import TaskPackage
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.providers import live
from edara.framework.providers.recovery_policy import retryable
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage import model_recovery_adapter as recovery
from edara.framework.storage.workspace import dump
from test_live_execution import live_workspace as base_workspace


PARTIAL = b'\n{"id":"incomplete-provider-response"'


def live_workspace(tmp_path, monkeypatch, **options):
    repo, config, clock = base_workspace(tmp_path, monkeypatch, **options)
    root = repo.root_task()
    task = root.model_copy(update={"task_id": repo.run_id + ":deadline-summary-worker", "role": "evidence",
        "parent_task_id": root.task_id, "target_id": "method", "work_kind": "extract",
        "package_id": "deadline-summary-package", "allowed_capabilities": ()})
    package = TaskPackage(package_id=task.package_id, task_id=task.task_id, run_id=repo.run_id,
        target_id="method", question="Isolated transport verification", question_revision=1, evidence_revision=0,
        obligations=("extract",), conditions=(), counterevidence=(), gaps=(), source_ids=(), document_ids=(),
        required_span_ids=(), artifact_ids=(), input_token_limit=32768, output_token_limit=2048)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, task.package_id, task.task_id, dump(package)))
    return repo, config, clock


class ControlledHTTP(httpx.AsyncBaseTransport):
    def __init__(self, phase, *, close_gate=None, close_error=None, complete=False, content=None):
        self.phase, self.close_gate, self.close_error = phase, close_gate, close_error
        self.complete = complete
        self.content = content or '{"kind":"working_summary","notes":"saved"}'
        self.started, self.close_started = asyncio.Event(), asyncio.Event()
        self.requests = []
        self.closed = False
        self.stream_closed = False

    async def handle_async_request(self, request):
        self.requests.append(request)
        if self.complete:
            body = {"model": "fixture-model-v1", "choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": self.content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()))
        if self.phase == "response_headers":
            self.started.set()
            await asyncio.Event().wait()
        outer = self

        class PartialStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield PARTIAL
                outer.started.set()
                await asyncio.Event().wait()

            async def aclose(self):
                outer.stream_closed = True

        return httpx.Response(200, headers={"x-request-id": "original-id", "set-cookie": "private-cookie"},
                              stream=PartialStream())

    async def aclose(self):
        self.close_started.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


def install(monkeypatch, transport):
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "dummy-never-leave-fixture")
    monkeypatch.setattr(live.httpx, "AsyncHTTPTransport", lambda **kwargs: transport)


async def invoke(calls, operation):
    profile = calls.repository.live_config().models["summary"]
    task = calls.repository.task(calls.repository.run_id + ":deadline-summary-worker")
    return await calls.invoke(operation, task,
        [HumanMessage(content="Summarize this exact isolated fixture.")], [],
        lambda: pytest.fail("The live boundary must use its frozen sender"),
        model_identity=f"edara-live:{profile.profile_id}:{profile.model}", output_limit=2048, parameters={})


async def reached(task, event):
    """An early fixture exception must fail instead of hiding behind a latch."""
    waiter = asyncio.create_task(event.wait())
    done, _ = await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
    if task in done and not event.is_set():
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        task.result()
        pytest.fail("Call completed before the expected HTTP boundary")
    await waiter


def transfer(repo, operation):
    with repo.workspace.connection() as db:
        value = recovery.get(db, recovery.PREFIX + "transfer:" + operation + ":1")
    return (value, repo.blobs.get(ScopedBlob.model_validate(value["evidence_ref"]))) if value else (None, None)


@pytest.mark.parametrize("phase", ["response_headers", "body"])
def test_deadline_preserves_actual_partial_transfer_only_after_close(tmp_path, monkeypatch, phase):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=0.02)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/deadline"

    async def run():
        gate = asyncio.Event()
        transport = ControlledHTTP(phase, close_gate=gate)
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.close_started)
        assert not task.done() and not transport.closed
        before = deepcopy(calls.ledger.row(operation))
        assert before["phase"] == "dispatching" and before["send_count"] == 1
        assert before["reserved_microusd"] == before["quote"]["cost_bound_microusd"]
        assert transfer(repo, operation) == (None, None)
        gate.set()
        with pytest.raises(FrameworkError, match="deadline elapsed") as failed:
            await task
        assert failed.value.code == "outcome_unknown" and transport.closed
        if phase == "body":
            assert transport.stream_closed
        row = calls.ledger.row(operation)
        assert row["phase"] == "outcome_unknown" and row["send_count"] == 1
        assert row["request"] == before["request"] and row["reserved_microusd"] == before["reserved_microusd"]
        assert row["cost_microusd"] is None and row["response"] is None
        fact, evidence = transfer(repo, operation)
        expected = PARTIAL if phase == "body" else b""
        assert evidence["transport_closed"] is True and evidence["error_type"] == "TimeoutError"
        assert evidence["phase"] == phase and evidence["http_status"] == (200 if phase == "body" else None)
        assert evidence["request_fingerprint"] == row["request"]["prepared_call"]["request_fingerprint"]
        assert base64.b64decode(evidence["partial_response_base64"]) == expected
        assert evidence["received_bytes"] == len(expected) and retryable(fact["classification"])
        assert "private-cookie" not in json.dumps(evidence) and "dummy-never-leave-fixture" not in json.dumps(evidence)
        with repo.workspace.connection() as db:
            assert recovery.binding(db, operation) is None
        assert len(transport.requests) == 1

    asyncio.run(run())


def test_caller_cancellation_is_not_a_deadline_or_retry_authority(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=60)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/cancelled"

    async def run():
        gate = asyncio.Event()
        transport = ControlledHTTP("body", close_gate=gate)
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.started)
        before = deepcopy(calls.ledger.row(operation))
        task.cancel()
        await reached(task, transport.close_started)
        assert not task.done()
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        fact, evidence = transfer(repo, operation)
        assert transport.closed and evidence["error_type"] == "CancelledError"
        assert not retryable(fact["classification"])
        with repo.workspace.connection() as db:
            assert recovery.binding(db, operation) is None
        row = calls.ledger.row(operation)
        assert row["send_count"] == 1 and row["reserved_microusd"] == before["reserved_microusd"]
        assert row["cost_microusd"] is None and len(transport.requests) == 1

    asyncio.run(run())


@pytest.mark.parametrize("interruption", ["close_failure", "second_cancellation"])
def test_incomplete_close_cannot_claim_closed_deadline_evidence(tmp_path, monkeypatch, interruption):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=0.02)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/close-incomplete"

    async def run():
        gate = asyncio.Event()
        transport = ControlledHTTP("body", close_gate=gate,
            close_error=RuntimeError("offline close did not complete") if interruption == "close_failure" else None)
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.close_started)
        if interruption == "close_failure":
            gate.set()
            with pytest.raises(RuntimeError, match="close did not complete"):
                await task
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not transport.closed and transfer(repo, operation) == (None, None)
        row = calls.ledger.row(operation)
        assert row["phase"] == "outcome_unknown" and row["send_count"] == 1
        assert row["reserved_microusd"] == row["quote"]["cost_bound_microusd"]
        assert row["cost_microusd"] is None and len(transport.requests) == 1

    asyncio.run(run())


@pytest.mark.parametrize("boundary", ["after_dispatch", "after_response_saved", "after_settlement"])
def test_completed_raw_and_settlement_replay_never_send_again(tmp_path, monkeypatch, boundary):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    operation = repo.run_id + "/summary/completed"
    transport = ControlledHTTP("body", complete=True)
    install(monkeypatch, transport)

    def fault(at, identity):
        if at == boundary:
            raise RuntimeError("isolated recorded interruption")

    calls = AsyncCalls(repo, fault=fault)
    with pytest.raises(RuntimeError, match="recorded interruption"):
        asyncio.run(invoke(calls, operation))
    original = calls.ledger.row(operation)
    assert original["raw_response"] and transport.closed
    calls = AsyncCalls(repo)
    asyncio.run(invoke(calls, operation))
    settled = deepcopy(calls.ledger.row(operation))
    asyncio.run(invoke(calls, operation))
    assert calls.ledger.row(operation) == settled and settled["send_count"] == 1
    assert settled["raw_response"] == original["raw_response"] and len(transport.requests) == 1
    assert settled["cost_microusd"] == 140 and settled["reserved_microusd"] == 0
    assert transfer(repo, operation) == (None, None)


@pytest.mark.parametrize("interruption", ["deadline", "caller", "close_failure", "connect_error", "connect_timeout"])
def test_complete_body_survives_interrupted_close_without_replacement(tmp_path, monkeypatch, interruption):
    timeout = 0.02 if interruption == "deadline" else 60
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=timeout)
    operation = repo.run_id + "/summary/complete-before-close"
    calls = AsyncCalls(repo)

    async def run():
        gate = asyncio.Event()
        close_errors = {"close_failure": RuntimeError("offline completed-response close failure"),
            "connect_error": httpx.ConnectError("offline cleanup connect error"),
            "connect_timeout": httpx.ConnectTimeout("offline cleanup connect timeout")}
        transport = ControlledHTTP("body", complete=True, close_gate=gate, close_error=close_errors.get(interruption))
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.close_started)
        if interruption == "caller":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif interruption in close_errors:
            gate.set()
            assert (await task).content == transport.content
        else:
            assert (await task).content == '{"kind":"working_summary","notes":"saved"}'
        original = calls.ledger.row(operation)
        assert original["raw_response"] and not transport.closed
        fact, evidence = transfer(repo, operation)
        assert evidence["transport_closed"] is False and evidence["response_complete"] is True
        assert not retryable(fact["classification"])  # No fabricated closed-transfer fact.
        if interruption == "caller":
            assert original["phase"] == "received_unsettled" and original["cost_microusd"] is None
        await invoke(calls, operation)
        row = deepcopy(calls.ledger.row(operation))
        await invoke(calls, operation)
        assert calls.ledger.row(operation) == row and row["raw_response"] == original["raw_response"]
        assert row["phase"] == "received" and row["send_count"] == 1 and row["cost_microusd"] == 140
        assert row["reserved_microusd"] == 0 and len(transport.requests) == 1

    asyncio.run(run())


@pytest.mark.parametrize("close_error", [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.ReadTimeout])
def test_partial_body_cleanup_errors_never_claim_unsent_or_closed(tmp_path, monkeypatch, close_error):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=0.02)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/partial-close-error"
    transport = ControlledHTTP("body", close_error=close_error("offline close interruption"))
    install(monkeypatch, transport)
    with pytest.raises(FrameworkError) as failed:
        asyncio.run(invoke(calls, operation))
    assert failed.value.code == "outcome_unknown"
    row = calls.ledger.row(operation)
    assert row["phase"] == "outcome_unknown" and row["send_count"] == 1
    assert row["reserved_microusd"] == row["quote"]["cost_bound_microusd"]
    fact, evidence = transfer(repo, operation)
    assert not transport.closed and evidence["transport_closed"] is False
    assert base64.b64decode(evidence["partial_response_base64"]) == PARTIAL
    assert not retryable(fact["classification"])
    with repo.workspace.connection() as db:
        assert recovery.binding(db, operation) is None
    assert len(transport.requests) == 1


def test_cancellation_after_complete_dispatch_captures_before_propagation(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    transport = ControlledHTTP("body", complete=True)
    install(monkeypatch, transport)
    operation = repo.run_id + "/summary/cancel-after-dispatch"

    def fault(at, identity):
        if at == "after_dispatch":
            raise asyncio.CancelledError()

    calls = AsyncCalls(repo, fault=fault)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(invoke(calls, operation))
    before = calls.ledger.row(operation)
    assert before["phase"] == "received_unsettled" and before["raw_response"]
    assert before["cost_microusd"] is None and transport.closed
    calls = AsyncCalls(repo)
    asyncio.run(invoke(calls, operation))
    after = calls.ledger.row(operation)
    assert after["raw_response"] == before["raw_response"] and after["send_count"] == 1
    assert after["cost_microusd"] == 140 and len(transport.requests) == 1


def test_host_finishes_original_complete_response_despite_cleanup_http_error(tmp_path, monkeypatch):
    from edara.framework.runtime import host
    repo, _, _ = base_workspace(tmp_path, monkeypatch)
    transport = ControlledHTTP("body", complete=True, close_error=httpx.ReadTimeout("offline cleanup timeout"),
        content='{"action":"stop","reason":"Offline complete response was retained"}')
    install(monkeypatch, transport)
    calls = AsyncCalls(repo)
    result = asyncio.run(host.run(repo, calls))
    assert result["observation"]["stopped"] and not result["failures"]
    rows = deepcopy(calls.rows())
    assert len(rows) == 1 and rows[0]["phase"] == "received" and rows[0]["send_count"] == 1
    assert rows[0]["cost_microusd"] == 140 and rows[0]["reserved_microusd"] == 0
    asyncio.run(host.run(repo, calls, resume=True))
    assert calls.rows() == rows and len(transport.requests) == 1


@pytest.mark.parametrize("boundary", ["record_transfer", "capture_raw"])
def test_repeated_cancellation_drains_complete_raw_persistence(tmp_path, monkeypatch, boundary):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=60)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/double-cancel"
    entered, release = Event(), Event()
    original = recovery.record_transfer if boundary == "record_transfer" else calls.ledger.capture_raw

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    if boundary == "record_transfer":
        monkeypatch.setattr(recovery, "record_transfer", blocked)
    else:
        monkeypatch.setattr(calls.ledger, "capture_raw", blocked)

    async def run():
        transport = ControlledHTTP("body", complete=True, close_gate=asyncio.Event())
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.close_started)
        task.cancel()
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        original_row = calls.ledger.row(operation)
        assert original_row["phase"] == "received_unsettled" and original_row["raw_response"]
        assert original_row["send_count"] == 1 and original_row["cost_microusd"] is None
        reopened = AsyncCalls(repo)
        await invoke(reopened, operation)
        row = deepcopy(reopened.ledger.row(operation))
        await invoke(reopened, operation)
        assert reopened.ledger.row(operation) == row and row["raw_response"] == original_row["raw_response"]
        assert row["phase"] == "received" and row["cost_microusd"] == 140
        assert row["reserved_microusd"] == 0 and row["send_count"] == 1 and len(transport.requests) == 1

    asyncio.run(run())


@pytest.mark.parametrize("failure_boundary", ["record_transfer", "capture_raw"])
def test_persistence_failure_keeps_original_cancellation_and_capture_priority(tmp_path, monkeypatch, failure_boundary):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=60)
    calls, operation = AsyncCalls(repo), repo.run_id + "/summary/persist-failure"

    def fail(*args, **kwargs):
        raise RuntimeError("isolated " + failure_boundary + " failure")

    if failure_boundary == "record_transfer":
        monkeypatch.setattr(recovery, "record_transfer", fail)
    else:
        monkeypatch.setattr(calls.ledger, "capture_raw", fail)

    async def run():
        transport = ControlledHTTP("body", complete=True, close_gate=asyncio.Event())
        install(monkeypatch, transport)
        task = asyncio.create_task(invoke(calls, operation))
        await reached(task, transport.close_started)
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as failed:
            await task
        assert isinstance(failed.value.__cause__, RuntimeError)
        assert str(failed.value.__cause__) == "isolated " + failure_boundary + " failure"
        row = calls.ledger.row(operation)
        assert row["send_count"] == 1 and row["cost_microusd"] is None and len(transport.requests) == 1
        if failure_boundary == "record_transfer":
            assert row["phase"] == "received_unsettled" and row["raw_response"]
            await invoke(AsyncCalls(repo), operation)
            assert calls.ledger.row(operation)["cost_microusd"] == 140 and len(transport.requests) == 1
        else:
            assert row["phase"] == "dispatching" and row.get("raw_response") is None
            assert row["reserved_microusd"] == row["quote"]["cost_bound_microusd"]

    asyncio.run(run())
