"""Native local ToolNode batches keep SQLite writes outside their async queue."""
import asyncio
import json
import sqlite3
from threading import Event, Lock, Thread
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.context import ContextBuilder
from edara.framework.runtime import science, proposal
from edara.framework.storage.async_calls import AsyncCalls

from test_readonly_batches import batch_worker, calls_for, tool_rows
from test_review_source_coverage import review_fixture
from test_proposal_storage import pending_candidate
from test_single_action_agent import worker


def test_native_large_batch_serializes_sqlite_receipts(tmp_path, monkeypatch):
    repo, task, calls, requests, wires, spans = batch_worker(tmp_path, monkeypatch, count=35)
    entered, release, conflict = Event(), Event(), Event()
    guard, claimed, errors = Lock(), [], []
    original_connection, original_record = repo.workspace.open_connection, repo.record_tool_use

    def short_wait_connection():
        db = original_connection()
        db.execute("PRAGMA busy_timeout=50")
        return db

    def contended_record(*args):
        with guard:
            first = not claimed
            claimed.append(args[1])
        if first:
            # A real application writer is held across an event barrier. Under
            # the old concurrent middleware another local tool enters SQLite
            # and actually times out; the new queue waits outside SQLite.
            with repo.workspace.transaction() as db:
                db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()
                entered.set()
                assert release.wait(5)
        try:
            return original_record(*args)
        except sqlite3.OperationalError as error:
            errors.append(error)
            conflict.set()
            raise

    def release_writer():
        assert entered.wait(10)
        conflict.wait(0.3)
        release.set()

    monkeypatch.setattr(repo.workspace, "open_connection", short_wait_connection)
    monkeypatch.setattr(repo, "record_tool_use", contended_record)
    coordinator = Thread(target=release_writer)
    coordinator.start()
    try:
        result = worker(repo, task, calls)
    finally:
        release.set()
        coordinator.join(10)
    assert not coordinator.is_alive() and not errors
    assert len(claimed) == len(tool_rows(repo, task)) == 35
    assert {span.span_id for span in spans} <= {read.span_id for read in result.read_set}
    assert len([item for item in wires[-1]["messages"] if item["role"] == "tool"]) == 35
    assert repo.submit(task, result).status == "recorded"


def test_large_batch_partial_checkpoint_reuses_original_response(tmp_path, monkeypatch):
    repo, task, calls, requests, wires, spans = batch_worker(tmp_path, monkeypatch, count=35)
    original, completed, crashed = repo.read_span, [], []
    sends = len(requests)

    def cut(assigned, identity):
        result = original(assigned, identity)
        completed.append(identity)
        if identity == spans[7].span_id and not crashed:
            crashed.append(True)
            raise RuntimeError("interrupted local batch after committed reading")
        return result

    monkeypatch.setattr(repo, "read_span", cut)
    with pytest.raises(RuntimeError, match="interrupted local batch"):
        worker(repo, task, calls)
    assert len(requests) == sends + 1
    assert {span.span_id for span in spans[:8]} <= set(completed)
    original_response = calls.ledger.row(task.task_id + "/worker/0")
    assert original_response["send_count"] == 1
    result = worker(repo, task, AsyncCalls(repo))
    assert len(requests) == sends + 2
    assert {span.span_id for span in spans} <= {read.span_id for read in result.read_set}
    assert len(tool_rows(repo, task)) == 35
    assert len([item for item in wires[-1]["messages"] if item["role"] == "tool"]) == 35
    assert calls.ledger.row(task.task_id + "/worker/0") == original_response
    assert repo.submit(task, result).status == "recorded"
    rows = calls.rows()  # The first formal submission legitimately consumes its original responses.
    assert worker(repo, task, AsyncCalls(repo)) == result
    assert calls.rows() == rows and len(requests) == sends + 2


def test_large_unauthorized_batch_still_executes_no_reads(tmp_path, monkeypatch):
    repo, task, calls, requests, _, _ = batch_worker(tmp_path, monkeypatch, count=35, invalid="scope")
    ContextBuilder(repo).build(task)  # Establish mandatory package reads before testing this rejected batch.
    before = repo.science_reads(task.task_id)
    sends = len(requests)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == "scope_violation"
    assert not tool_rows(repo, task) and repo.science_reads(task.task_id) == before
    assert len(requests) == sends + 1


@pytest.mark.parametrize("family", ["science", "proposal"])
def test_cancelled_local_call_drains_sqlite_before_unlock(tmp_path, family):
    if family == "science":
        repo, task, document = review_fixture(tmp_path)
        calls = calls_for(document.spans[:2], "cancel")
        validate, middleware = science.validate_batch, science.ToolAuthorization
        read = lambda call: repo.read_span(task, call["args"]["span_id"])
    else:
        repo, task, _, _ = pending_candidate(tmp_path)
        calls = [{"id": f"cancel-{index}", "name": "read_artifact", "args": {"artifact_id": identity}}
                 for index, identity in enumerate(repo.package(task).artifact_ids[:2])]
        validate, middleware = proposal.validate_batch, proposal.ToolAuthorization
        read = lambda call: repo.read_artifact(task, call["args"]["artifact_id"])
    assert len(calls) == 2
    response = AIMessage(content="", tool_calls=calls)
    validate(response, task, repo)
    entered, release, second_started = Event(), Event(), Event()
    completed = []

    def local_read(call):
        if call["id"] == calls[0]["id"]:
            with repo.workspace.transaction() as db:
                db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()
                entered.set()
                assert release.wait(5)
        else:
            second_started.set()
            assert release.is_set()
        value = read(call)
        completed.append(call["id"])
        return ToolMessage(content=json.dumps(value), name=call["name"], tool_call_id=call["id"])

    async def exercise():
        boundary = middleware(task, repo)

        async def handler(request):
            return await asyncio.to_thread(local_read, request.tool_call)

        requests = [SimpleNamespace(tool_call=call, state={"messages": [response]}) for call in calls]
        first = asyncio.create_task(boundary.awrap_tool_call(requests[0], handler))
        assert await asyncio.to_thread(entered.wait, 5)
        second = asyncio.create_task(boundary.awrap_tool_call(requests[1], handler))
        try:
            first.cancel()
            await asyncio.sleep(0)
            first.cancel()  # Repeated cancellation still cannot release a running SQLite thread.
            await asyncio.sleep(0)
            assert not second_started.is_set() and not first.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        return await second

    result = asyncio.run(exercise())
    assert result.tool_call_id == calls[1]["id"] and completed == [call["id"] for call in calls]
    assert all(any(row[0] == f"{task.task_id}/{call['id']}" for row in tool_rows(repo, task)) for call in calls)


@pytest.mark.parametrize("family", [science, proposal])
@pytest.mark.parametrize("mode", ["remote", "remote_locate", "other_task"])
def test_local_queue_does_not_serialize_remote_calls_or_other_tasks(family, mode):
    async def exercise():
        task = SimpleNamespace(allowed_capabilities=("locate", "read_span"))
        repo = SimpleNamespace(package=lambda _: SimpleNamespace(selector="jev" if mode == "remote_locate" else "lexical"))
        first, second = family.ToolAuthorization(task, repo), family.ToolAuthorization(task, repo)
        started, release = [], asyncio.Event()

        async def execute(request, handler):
            started.append(request.tool_call["id"])
            await release.wait()
            return request.tool_call["id"]

        first._execute = second._execute = execute
        name = {"remote": "search", "remote_locate": "locate", "other_task": "read_span"}[mode]
        requests = [SimpleNamespace(tool_call={"name": name, "id": str(index)}) for index in range(2)]
        owners = [first, second if mode == "other_task" else first]
        pending = [asyncio.create_task(owner.awrap_tool_call(request, None)) for owner, request in zip(owners, requests)]
        try:
            for _ in range(4):
                await asyncio.sleep(0)
            assert started == ["0", "1"]
        finally:
            release.set()
        assert await asyncio.gather(*pending) == ["0", "1"]

    asyncio.run(exercise())
