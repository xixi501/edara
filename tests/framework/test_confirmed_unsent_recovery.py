"""Opt-in connect recovery through the existing host, graphs and operation ledger."""
import asyncio
import base64
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig, RawModelResponse
from edara.framework.providers import live
from edara.framework.runtime import host
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.resources import confirmed_unsent_diagnostic
from edara.framework.storage.workspace import Workspace
import test_live_execution as fixture


POLICY = {"policy": "edara.confirmed-unsent-recovery/v1", "max_additional_retries": 3, "base_delay_seconds": 5}
PROOF = json.dumps({"rule_version": "edara.connect-before-http/v1", "phase": "connect", "exception_class": "ConnectError"}, sort_keys=True)


def enable(monkeypatch):
    original = fixture.preview

    def configured(*args, **kwargs):
        result = deepcopy(original(*args, **kwargs))
        result["config"]["confirmed_unsent_recovery"] = POLICY
        return result

    monkeypatch.setattr(fixture, "preview", configured)


def advancing_sleep(monkeypatch, clock):
    original = asyncio.sleep
    delays = []

    async def sleep(delay, *args, **kwargs):
        if delay > 0:
            delays.append(delay)
            clock.value += delay
        await original(0)

    monkeypatch.setattr(host.asyncio, "sleep", sleep)
    return delays


def test_default_configuration_serialization_and_fixed_opt_in():
    original = fixture.config().model_dump(mode="json")
    assert "confirmed_unsent_recovery" not in original
    assert LiveRunConfig.model_validate(original).model_dump(mode="json") == original
    explicit = LiveRunConfig.model_validate({**original, "confirmed_unsent_recovery": POLICY})
    assert explicit.model_dump(mode="json")["confirmed_unsent_recovery"] == POLICY
    for key, value in (("max_additional_retries", 4), ("base_delay_seconds", 1)):
        with pytest.raises(ValidationError):
            LiveRunConfig.model_validate({**original, "confirmed_unsent_recovery": {**POLICY, key: value}})


def test_confirmed_connect_failure_retries_same_operation(tmp_path, monkeypatch):
    enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = fixture.install_sender(monkeypatch, *[FrameworkError("not_sent", PROOF) for _ in range(3)],
        ('{"action":"stop","reason":"Offline complete fixture"}', "stop", 10))
    delays = advancing_sleep(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = asyncio.run(host.run(repo, calls))
    assert result["observation"]["stopped"] and not result["resource_waits"]
    assert delays == [5, 10, 20] and len(sent) == 4
    assert len({p.request_fingerprint for p in sent}) == 1
    rows = calls.rows()
    assert len(rows) == 1 and rows[0]["send_count"] == 4
    assert rows[0]["cost_microusd"] == 140 and rows[0]["reserved_microusd"] == 0
    assert calls.ledger.summary()["spent_microusd"] == 140
    assert len(rows[0]["consumed_by"]) == 1
    attempts = rows[0]["attempts"]
    assert [a["phase"] for a in attempts] == ["not_sent"] * 3 + ["received"]
    for number, entry in enumerate(attempts[:3], 1):
        proof = confirmed_unsent_diagnostic(entry["diagnostic"])
        assert proof["original_diagnostic"] == PROOF
        assert proof["confirmed_unsent_recovery"]["failed_send_count"] == number
    before = calls.rows()
    asyncio.run(host.run(repo, calls, resume=True))
    assert calls.rows() == before and len(sent) == 4


def test_recovery_cap_survives_resume_without_new_send(tmp_path, monkeypatch):
    enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = fixture.install_sender(monkeypatch, *[FrameworkError("not_sent", PROOF) for _ in range(4)])
    delays = advancing_sleep(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = asyncio.run(host.run(repo, calls))
    assert len(sent) == 4 and delays == [5, 10, 20]
    wait = result["resource_waits"][repo.root_task().task_id]
    assert wait["automatic_retries_exhausted"] and not wait["resume_required"]
    before = calls.rows()
    assert len(before) == 1 and before[0]["send_count"] == 4 and before[0]["reserved_microusd"] == 0
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    result = asyncio.run(host.run(reopened, AsyncCalls(reopened), resume=True))
    assert result["resource_waits"][repo.root_task().task_id]["automatic_retries_exhausted"]
    assert calls.rows() == before and len(sent) == 4
    with pytest.raises(FrameworkError) as error:
        calls.ledger.claim(before[0]["operation_id"])
    assert error.value.code == "resource_limit"


def test_restart_retains_remaining_deadline_and_request(tmp_path, monkeypatch):
    enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = fixture.install_sender(monkeypatch, FrameworkError("not_sent", PROOF),
        ('{"action":"stop","reason":"Offline complete fixture"}', "stop", 10))
    original_sleep = asyncio.sleep

    async def interrupted_sleep(delay):
        if delay > 0:
            raise RuntimeError("interrupted while waiting")
        await original_sleep(0)

    monkeypatch.setattr(host.asyncio, "sleep", interrupted_sleep)
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError, match="while waiting"):
        asyncio.run(host.run(repo, calls))
    original = calls.rows()[0]
    deadline = json.loads(original["diagnostic"])["confirmed_unsent_recovery"]["retry_at"]
    assert deadline == clock.value + 5
    assert calls.ledger.claim(original["operation_id"]).retry_at == deadline
    clock.value += 2
    monkeypatch.setattr(host.asyncio, "sleep", original_sleep)
    delays = advancing_sleep(monkeypatch, clock)
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    result = asyncio.run(host.run(reopened, recovered, resume=True))
    assert result["observation"]["stopped"] and delays == [3]
    assert len(sent) == 2 and recovered.rows()[0]["send_count"] == 2
    assert recovered.rows()[0]["request"] == original["request"]
    assert recovered.rows()[0]["attempts"][0]["diagnostic"] == original["diagnostic"]


@pytest.mark.parametrize("opt_in,reason", [(False, PROOF), (True, "Credential unavailable"),
    (True, "connect failed"), (True, json.dumps({"rule_version": "other", "phase": "connect", "exception_class": "ConnectError"}))])
def test_default_and_unproved_not_sent_stay_suspended(tmp_path, monkeypatch, opt_in, reason):
    if opt_in:
        enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = fixture.install_sender(monkeypatch, FrameworkError("not_sent", reason))
    delays = advancing_sleep(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = asyncio.run(host.run(repo, calls))
    assert len(sent) == 1 and delays == []
    assert result["resource_waits"][repo.root_task().task_id]["resume_required"]
    assert calls.rows()[0]["diagnostic"] == reason


@pytest.mark.parametrize("received", [False, True], ids=["unknown", "received-unsettled-400"])
def test_unknown_and_received_failures_are_never_resent(tmp_path, monkeypatch, received):
    enable(monkeypatch)
    repo, _, clock = fixture.live_workspace(tmp_path, monkeypatch)
    sent = []

    async def sender(prepared, profile):
        sent.append(prepared)
        if not received:
            raise FrameworkError("outcome_unknown", "Outcome not established")
        return RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(b'{"error":{"message":"Saved fixture HTTP error"}}').decode())

    monkeypatch.setattr(live, "send_raw", sender)
    delays = advancing_sleep(monkeypatch, clock)
    calls = AsyncCalls(repo)
    asyncio.run(host.run(repo, calls))
    original = calls.rows()[0]
    assert original["reserved_microusd"] > 0 and not delays
    asyncio.run(host.run(repo, calls, resume=True))
    assert len(sent) == 1 and calls.rows()[0] == original


def test_policy_memory_summary_recovers_in_the_original_host_graph(tmp_path, monkeypatch):
    from test_policy_memory import setup_policy, audit
    enable(monkeypatch)
    repo, clock, successful, seen = setup_policy(tmp_path, monkeypatch, summarize=True)
    original = live.send_raw
    failed = []

    async def sender(prepared, profile):
        prompt = json.loads(next(m["content"] for m in prepared.body["messages"] if m["role"] == "user"))
        if prompt.get("kind") == "quoted_research_memory" and not failed:
            failed.append(prepared)
            raise FrameworkError("not_sent", PROOF)
        return await original(prepared, profile)

    monkeypatch.setattr(live, "send_raw", sender)
    delays = advancing_sleep(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = asyncio.run(host.run(repo, calls))
    assert result["observation"]["stopped"] and len(failed) == 1 and len(successful) == 4
    assert delays == [5] and seen[-1]["summary"]["status"] == "ready"
    summary = [row for row in calls.rows() if row["kind"] == "summary"]
    assert len(summary) == 1 and summary[0]["send_count"] == 2
    assert all(row["send_count"] == 1 for row in calls.rows() if row["kind"] != "summary")
    assert calls.ledger.summary()["spent_microusd"] == 560 and calls.ledger.summary()["held_microusd"] == 0
    assert {row[1] for row in audit(repo)["consumed"]} == {row["operation_id"] for row in calls.rows()}


def test_worker_working_summary_wait_survives_sibling_completion(tmp_path, monkeypatch):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from edara.framework import context as middleware_module
    from edara.framework.runtime.control import control_graph
    from live_candidate_fixture import LiveCandidateFixture
    enable(monkeypatch)
    middleware = middleware_module.science_middleware

    def review_summary(*args, **kwargs):
        # Change only the test's summary trigger, retaining the actual agent,
        # summarizer, task package, ledger and scientific submission validators.
        if args[1].work_kind == "review":
            kwargs.update(summary_trigger=("messages", 2), summary_keep=("messages", 1))
        return middleware(*args, **kwargs)

    monkeypatch.setattr(middleware_module, "science_middleware", review_summary)
    live_fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    for kind in ("acquire", "extract"):
        live_fixture.execute(live_fixture.dispatch(kind))
    reviewer = live_fixture.dispatch("review")
    repo, calls = live_fixture.repo, live_fixture.calls
    clock = repo.workspace.clock
    original_sender = live.send_raw
    original_sleep = asyncio.sleep
    failed, recovered = [], []
    first_read = []

    def response(prepared, profile, content):
        body = {"model": profile.model, "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": json.dumps(content)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    async def sender(prepared, profile):
        if profile.profile_id == "policy":
            return response(prepared, profile, {"action": "wait", "reason": "Wait for the assigned independent source review"})
        if profile.profile_id == "summary":
            quoted = json.loads(next(m["content"] for m in prepared.body["messages"] if m["role"] == "user"))
            assert quoted["kind"] == "quoted_working_history"
            if not failed:
                failed.append((clock.value, prepared))
                raise FrameworkError("not_sent", PROOF)
            recovered.append((clock.value, prepared))
            return response(prepared, profile, {"kind": "working_summary", "notes": "Keep original source conditions and unresolved transfer limitations; use recorded tool receipts."})
        if profile.profile_id == "reviewer" and not first_read:
            packet = next(json.loads(m["content"]) for m in prepared.body["messages"]
                          if m["role"] == "user" and json.loads(m["content"]).get("kind") == "task_package")
            first_read.append(prepared)
            clock.advance()  # Match the fixture sender's successful-call clock progression.
            body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": [{"id": "recovery-read", "type": "function",
                    "function": {"name": "read_span", "arguments": json.dumps({"span_id": packet["package"]["required_span_ids"][0]})}}]}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
            return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        return await original_sender(prepared, profile)

    monkeypatch.setattr(live, "send_raw", sender)
    sibling = next(task for task in repo.tasks() if task.work_kind == "extract")
    completed_sibling = []
    clock.advance()

    async def exercise():
        async def no_hook(*_):
            pass
        # Warm the real main control checkpoint at the next actual decision;
        # the helper's earlier dispatches used separate setup control threads.
        with repo.workspace.connection() as db:
            ordinal = db.execute("SELECT count(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, calls, saver, no_hook)
            await graph.ainvoke({"round_index": ordinal}, {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")
        before = calls.ledger.summary()["spent_microusd"]
        waiting = asyncio.Event()
        loop = asyncio.get_running_loop()
        lookup = calls.ledger.confirmed_unsent_recovery

        def observe_wait(task_id, reason=None):
            fact = lookup(task_id, reason)
            if task_id == reviewer.task_id and reason is not None and fact is not None:
                loop.call_soon_threadsafe(waiting.set)
            return fact

        monkeypatch.setattr(calls.ledger, "confirmed_unsent_recovery", observe_wait)

        async def hook(boundary, task_id):
            if boundary == "after_science_commit" and task_id == sibling.task_id and not completed_sibling:
                await asyncio.wait_for(waiting.wait(), timeout=30)
                await original_sleep(0.01)
                clock.value += 2
                completed_sibling.append(clock.value)
            if boundary == "after_science_commit" and task_id == reviewer.task_id:
                repo.pause(True)

        delays = advancing_sleep(monkeypatch, clock)
        output = await asyncio.wait_for(host.run(repo, calls, resume=True, hooks=hook), timeout=60)
        return output, before, delays

    output, before, delays = asyncio.run(exercise())
    assert output["observation"]["paused"] and repo.receipt(reviewer.task_id).status == "recorded"
    assert len(failed) == 1 and len(recovered) == 3 and completed_sibling
    assert recovered[0][0] == failed[0][0] + 5
    assert completed_sibling[0] == failed[0][0] + 2 and delays == [3]
    assert failed[0][1].request_fingerprint == recovered[0][1].request_fingerprint
    rows = [row for row in calls.rows() if row["task_id"] == reviewer.task_id]
    summaries = [row for row in rows if row["kind"] == "summary"]
    # The three source paragraphs require three reads and a final review;
    # each later model step has its own working summary, only the first retries.
    assert len(summaries) == 3 and [row["send_count"] for row in summaries] == [2, 1, 1]
    assert len(rows) == 7 and all(row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert all(row["send_count"] == 1 for row in rows if row["kind"] == "model")
    assert calls.ledger.summary()["spent_microusd"] - before == 980
    assert all(len(row["consumed_by"]) == 1 for row in rows)


@pytest.mark.parametrize("reason", ["not-json", '{"rule_version":"edara.connect-before-http/v1","phase":"connect","exception_class":[]}',
    '{"rule_version":"edara.connect-before-http/v1","phase":"connect","exception_class":{}}',
    '{"rule_version":"other","rule_version":"edara.connect-before-http/v1","phase":"connect","exception_class":"ConnectError"}'])
def test_malformed_diagnostic_is_not_a_recovery_proof(reason):
    assert confirmed_unsent_diagnostic(reason) is None
