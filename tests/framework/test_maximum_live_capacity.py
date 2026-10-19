"""Maximum admission and all live adapters with real SQLite and mock sends."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, AIMessage

from edara.framework.domain.contracts import FrameworkError, ResourceScope
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.workspace import AdmissionWait, Task
from edara.framework.profiles.live import preview, settings
from edara.framework.providers.model_factory import backend_for
from edara.framework.providers.concurrent_recorded import ConcurrentRecordedModel
from edara.framework.context.recorded import ScienceRecordedModel
from edara.framework.storage import live_repository
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.capacity import preview_saved_requests
from edara.framework.storage.run_repository import RunRepository
from edara.framework.storage.workspace import Workspace, dump
from test_live_execution import Clock, install_sender, invoke, evaluation_task
from test_live_profile import PARSER, public_case
from test_live_provider import config


def maximum_workspace(tmp_path, monkeypatch, *, output=70000, price=None):
    models = {role: model.model_copy(update={"capacity_policy": "max_available/v1",
        "capability_checked_on": "2026-10-16", "reasoning_in_output": True,
        "parameters": {}, "max_output_tokens": output, "context_window": 200000,
        **({"pricing": model.pricing.model_copy(update=price)} if price else {})})
        for role, model in config().models.items()}
    frozen = LiveRunConfig.model_validate(preview(public_case(), models, PARSER)["config"])
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda cfg, parser: {
        "status": "ready", "settings": settings(cfg, parser)})
    clock = Clock()
    workspace = Workspace.create(tmp_path / "workspace", clock=clock, mode="live")
    repo = live_repository.create_live_run(workspace, "shared-campaign", frozen, PARSER)
    return repo, frozen, clock


def run_call(calls, identity, **kwargs):
    return invoke(calls, identity, output_limit=None, **kwargs)


def database_state(repo):
    with repo.workspace.connection() as db:
        return tuple(db.iterdump()), sorted(p.name for p in repo.blobs.root.iterdir())


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement", None])
def test_original_capacity_replays_with_saved_budget_after_other_spending(tmp_path, monkeypatch, boundary):
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10), ('{"other":true}', "stop", 20))
    def fault(at, _):
        if at == boundary:
            raise RuntimeError("fixture crash")
    calls = AsyncCalls(repo, fault=fault)
    if boundary:
        with pytest.raises(RuntimeError):
            run_call(calls, "original")
    else:
        run_call(calls, "original")
    original = calls.ledger.row("original")["request"]
    clock.advance()
    run_call(AsyncCalls(repo), "other")
    clock.advance()
    run_call(AsyncCalls(repo), "original")
    assert len(sent) == 2
    assert AsyncCalls(repo).ledger.row("original")["request"] == original
    decision = sent[0].capacity_decision
    assert sent[0].output_limit == 70000 and decision["timeout_seconds"] == 1800
    assert sent[0].body["max_tokens"] == decision["output_limit"]
    assert AsyncCalls(repo).ledger.summary()["spent_microusd"] == 320


def test_unknown_hold_is_in_next_budget_and_never_resent(tmp_path, monkeypatch):
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, RuntimeError("after network dispatch"), ('{"ok":true}', "stop", 10))
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError):
        run_call(calls, "unknown")
    original = calls.ledger.row("unknown")
    with pytest.raises(FrameworkError, match="no automatic resend"):
        run_call(calls, "unknown")
    clock.advance()
    run_call(calls, "next")
    snapshot = sent[1].capacity_decision["budget_snapshot"]
    assert snapshot["campaign"]["held_microusd"] == original["reserved_microusd"] > 0
    assert calls.ledger.row("unknown")["request"] == original["request"]
    assert calls.ledger.row("unknown")["reserved_microusd"] == original["reserved_microusd"]
    assert len(sent) == 2


def test_wait_rolls_back_operation_scope_and_blob_and_does_not_send(tmp_path, monkeypatch):
    repo, _, _ = maximum_workspace(tmp_path, monkeypatch)
    calls = AsyncCalls(repo)
    sent = install_sender(monkeypatch)
    with repo.workspace.transaction() as db:
        db.execute("UPDATE runs SET paused=1 WHERE run_id=?", (repo.run_id,))
    before = database_state(repo)
    with pytest.raises(AdmissionWait):
        run_call(calls, "waiting")
    assert database_state(repo) == before
    assert not sent


def test_budget_limited_output_is_maximal_and_honors_generation_reserve(tmp_path, monkeypatch):
    repo, _, clock = maximum_workspace(tmp_path, monkeypatch, price={
        "input_microusd_per_million": 0, "cached_input_microusd_per_million": 0,
        "output_microusd_per_million": 1_000_000_000})
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 13000), ('{"ok":true}', "stop", 1))
    calls = AsyncCalls(repo)
    run_call(calls, "first")
    assert sent[0].output_limit == 24000
    clock.advance()
    run_call(calls, "second")
    assert sent[1].output_limit == 11000
    assert sent[1].capacity_decision["constraints"]["binding"] == ["budget"]
    assert sent[1].quote.cost_bound_microusd == 11_000_000
    clock.advance()
    judge_repo, judge = evaluation_task(repo)
    sent = install_sender(monkeypatch, ('{"score":3}', "stop", 1))
    run_call(AsyncCalls(judge_repo), "judge", task=judge, role="judge_a")
    assert sent[0].output_limit == 6000


@pytest.mark.parametrize("role", ["evidence", "design", "reviewer"])
def test_scientific_adapters_ignore_obsolete_small_package_caps(tmp_path, monkeypatch, role):
    repo, frozen, _ = maximum_workspace(tmp_path, monkeypatch)
    # Base task authority tests transport wiring; scientific gates are not forged.
    authority = RunRepository(repo.workspace, repo.run_id)
    root = repo.root_task()
    task = root.model_copy(update={"task_id": root.task_id + ":" + role, "role": role,
        "parent_task_id": root.task_id, "work_kind": "extract" if role == "evidence" else "method" if role == "design" else "review"})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    model = ScienceRecordedModel(task=task, calls=AsyncCalls(authority), backend=backend_for(authority, task),
        operation_prefix="worker", operation_id="worker/0", input_limit=1, output_limit=1)
    asyncio.run(model.ainvoke([HumanMessage(content="Full evidence " * 200)]))
    assert sent[0].output_limit == 70000
    assert len(sent[0].body["messages"][0]["content"]) > 2000


def test_policy_adapter_and_outer_timeout_use_same_decision(tmp_path, monkeypatch):
    repo, _, _ = maximum_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    original = asyncio.wait_for
    timeouts = []
    async def wait_for(awaitable, timeout):
        timeouts.append(timeout)
        return await original(awaitable, timeout)
    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    root = repo.root_task()
    model = ConcurrentRecordedModel(task=root, calls=AsyncCalls(repo), backend=backend_for(repo, root), operation_prefix="policy")
    asyncio.run(model.ainvoke([HumanMessage(content="Complete Policy observation")]))
    assert timeouts == [sent[0].capacity_decision["timeout_seconds"]] == [1800]


def test_summary_has_its_own_capacity_not_worker_caps(tmp_path, monkeypatch):
    from edara.framework.context.middleware import RecordedSummarization
    repo, _, _ = maximum_workspace(tmp_path, monkeypatch)
    root = repo.root_task()
    task = root.model_copy(update={"task_id": root.task_id + ":worker", "role": "design", "work_kind": "method",
        "parent_task_id": root.task_id})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
    repo = RunRepository(repo.workspace, repo.run_id)
    monkeypatch.setattr(repo, "package", lambda _: SimpleNamespace(input_token_limit=1, output_token_limit=1), raising=False)
    sent = install_sender(monkeypatch, ('{"kind":"working_summary","notes":"Preserve unresolved questions"}', "stop", 10))
    backend = backend_for(repo, task)
    summary = RecordedSummarization(repo, task, AsyncCalls(repo), backend, trigger=("messages", 3), keep=("messages", 1))
    # Summary allocation unit test; its quoted synthetic history was already delivered.
    summary._delivered_history_cutoff = lambda state, previous: len(state["messages"])
    messages = [HumanMessage(content="Question " * 100), AIMessage(content="Working answer"),
        HumanMessage(content="More evidence " * 100), AIMessage(content="Unresolved"), HumanMessage(content="Continue")]
    result = asyncio.run(summary.abefore_model({"messages": messages, "pending_operation_id": "worker/0"}, None))
    assert result["summary_operation_ids"]
    assert sent[0].output_limit == 70000
    assert sent[0].profile_id == repo.live_config().models["summary"].profile_id


def test_preview_is_read_only_and_keeps_original_and_unknown_reservations(tmp_path, monkeypatch):
    repo, frozen, _ = maximum_workspace(tmp_path, monkeypatch)
    install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    run_call(AsyncCalls(repo), "original")
    before = database_state(repo)
    result = preview_saved_requests(repo.workspace, repo.run_id, frozen, ["original"])[0]
    assert result["status"] == "ready" and result["sends"] == 0
    assert result["request_parameters"]["max_tokens"] == result["output_limit"] == 70000
    assert "messages" not in result["request_parameters"]
    assert database_state(repo) == before


def test_partial_maximum_configuration_is_rejected(tmp_path, monkeypatch):
    _, frozen, _ = maximum_workspace(tmp_path, monkeypatch)
    value = frozen.model_dump(mode="json")
    value["models"]["summary"].pop("capacity_policy")
    with pytest.raises(ValueError, match="every configured live role"):
        LiveRunConfig.model_validate(value)


def test_parallel_full_hold_waits_then_replans_without_publishing(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from edara.framework.providers import live
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch, price={
        "input_microusd_per_million": 0, "cached_input_microusd_per_million": 0,
        "output_microusd_per_million": 1_000_000_000})
    ledger = AsyncCalls(repo).ledger
    messages = [HumanMessage(content="Complete concurrent input")]
    profile = frozen.models["policy"]
    identity = f"edara-live:{profile.profile_id}:{profile.model}"
    def claim(key):
        try:
            return ledger.maximum_call(key, repo.root_task(), messages, [], model_identity=identity)
        except AdmissionWait:
            return "waiting"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, ["one", "two"]))
    assert results.count("waiting") == 1
    winner = "one" if results[0] != "waiting" else "two"
    loser = "two" if winner == "one" else "one"
    prepared = results[0 if winner == "one" else 1][0]
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
    assert prepared.output_limit == 24000
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10), ('{"next":true}', "stop", 10))
    raw = asyncio.run(live.send_raw(prepared, profile))
    ledger.capture_raw(winner, raw.model_dump(mode="json"))
    ledger.settle_raw(winner, live.meter_response(raw, profile))
    clock.advance()
    run_call(AsyncCalls(repo), loser, messages=messages)
    assert sent[1].output_limit == 23990
    assert sent[1].capacity_decision["budget_snapshot"]["campaign"]["held_microusd"] == 0


def test_maximum_format_repair_replans_complete_input_but_replays_original(tmp_path, monkeypatch):
    from test_live_format_repair import ORIGINAL, FIXED, repair
    repo, _, clock = maximum_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    original = run_call(calls, "original")
    original_request = calls.ledger.row("original")["request"]
    clock.advance()
    fixed, _ = repair(calls, response=original, output_limit=None)
    assert json.loads(fixed.content) == FIXED
    assert sent[1].input_bound > sent[0].input_bound
    assert sent[1].capacity_decision["budget_snapshot"]["campaign"]["spent_microusd"] == 140
    assert sent[1].output_limit == 70000
    repair(calls, response=original, output_limit=None)
    assert len(sent) == 2 and calls.ledger.row("original")["request"] == original_request
    assert calls.ledger.summary()["spent_microusd"] == 320


def test_six_judge_requests_use_maximum_with_separate_tasks_and_private_previews_denied(tmp_path, monkeypatch):
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, *[('{"fixture_score":3}', "stop", 10)] * 6)
    for role in ("judge_a", "judge_b"):
        authority, original = evaluation_task(repo, role)
        for index in range(3):
            task = original.model_copy(update={"task_id": original.task_id + ":" + str(index),
                "budget_scope_id": repo.run_id + ":evaluation"})
            with repo.workspace.transaction() as db:
                db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
            model = ConcurrentRecordedModel(task=task, calls=AsyncCalls(authority),
                backend=backend_for(authority, task, purpose=role), operation_prefix=task.task_id)
            asyncio.run(model.ainvoke([HumanMessage(content="Complete fixture-only private packet " * 100)]))
            clock.advance()
    assert len(sent) == 6 and all(item.output_limit == 70000 for item in sent)
    assert {item.profile_id for item in sent} == {frozen.models[role].profile_id for role in ("judge_a", "judge_b")}
    assert all(next(scope for scope in item.capacity_decision["budget_snapshot"]["scopes"]
        if scope["scope_id"].endswith(":evaluation"))["limit_microusd"] == 6_000_000 for item in sent)
    operation = AsyncCalls(repo).ledger.rows()[0]["operation_id"]
    result = preview_saved_requests(repo.workspace, repo.run_id, frozen, [operation])[0]
    assert result["status"] == "not_ready" and result["diagnostic"] == "unauthorized"


def test_maximum_truncated_policy_remains_read_only_eligible_predecessor(tmp_path, monkeypatch):
    from edara.framework.storage.research_progress import failed_control_predecessor
    repo, _, _ = maximum_workspace(tmp_path, monkeypatch)
    task = repo.root_task()
    messages = [HumanMessage(content=dump({"role": "policy", "goal": task.goal,
        "observation": repo.observe().model_dump(mode="json")}))]
    sent = install_sender(monkeypatch, ("", "length", 70000))
    with pytest.raises(FrameworkError) as failure:
        run_call(AsyncCalls(repo), "truncated", messages=messages)
    assert failure.value.code == "model_output_truncated"
    repo.report_failure(task.task_id, failure.value.code, str(failure.value))
    repo.pause(True)
    before = database_state(repo)
    with repo.workspace.connection() as db:
        proof = failed_control_predecessor(repo.workspace, db, repo.run_id)
    assert proof["failed_operation_id"] == "truncated"
    assert database_state(repo) == before and len(sent) == 1


def test_settled_unknown_usage_is_not_a_temporarily_releasable_hold(tmp_path, monkeypatch):
    import base64
    from edara.framework.domain.live import RawModelResponse, Metering
    repo, frozen, _ = maximum_workspace(tmp_path, monkeypatch, price={
        "input_microusd_per_million": 0, "cached_input_microusd_per_million": 0,
        "output_microusd_per_million": 1_000_000_000})
    ledger = AsyncCalls(repo).ledger
    profile = frozen.models["policy"]
    messages = [HumanMessage(content="Complete input")]
    identity = f"edara-live:{profile.profile_id}:{profile.model}"
    prepared, _ = ledger.maximum_call("unmetered", repo.root_task(), messages, [], model_identity=identity)
    raw = RawModelResponse(status_code=200, headers={}, body_base64=base64.b64encode(b'{}').decode(),
                           request_fingerprint=prepared.request_fingerprint)
    ledger.capture_raw("unmetered", raw.model_dump(mode="json"))
    ledger.settle_raw("unmetered", Metering(status="unknown", pricing_version=profile.pricing.version, diagnostic="fixture missing usage"))
    before = database_state(repo)
    with pytest.raises(FrameworkError) as failure:
        ledger.maximum_call("next", repo.root_task(), messages, [], model_identity=identity)
    assert failure.value.code == "budget_exhausted"
    assert database_state(repo) == before


def test_not_sent_retry_keeps_original_and_cannot_bypass_task_budget(tmp_path, monkeypatch):
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch, price={
        "input_microusd_per_million": 0, "cached_input_microusd_per_million": 0,
        "output_microusd_per_million": 1_000_000_000})
    task = repo.root_task()
    task = task.model_copy(update={"resources": task.resources.model_copy(update={"budget_usd": 1})})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    sent = install_sender(monkeypatch, FrameworkError("not_sent", "explicit pre-send fixture"), ('{"ok":true}', "stop", 100))
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError, match="pre-send"):
        run_call(calls, "unsent")
    original = calls.ledger.row("unsent")["request"]
    assert sent[0].output_limit == 1000
    clock.advance()
    run_call(calls, "other")
    clock.advance()
    with pytest.raises(AdmissionWait, match="task budget"):
        run_call(calls, "unsent")
    assert calls.ledger.row("unsent")["request"] == original
    assert len(sent) == 2 and calls.ledger.row("unsent")["reserved_microusd"] == 0


def test_task_call_limit_is_not_refreshed_by_new_operation_id(tmp_path, monkeypatch):
    repo, frozen, clock = maximum_workspace(tmp_path, monkeypatch)
    task = repo.root_task()
    task = task.model_copy(update={"resources": task.resources.model_copy(update={"max_model_calls": 1})})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    calls = AsyncCalls(repo)
    run_call(calls, "original")
    clock.advance()
    before = database_state(repo)
    with pytest.raises(FrameworkError) as failure:
        run_call(calls, "another")
    assert failure.value.code == "resource_limit"
    assert database_state(repo) == before and len(sent) == 1
