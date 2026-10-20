"""Real live ledger transactions with deterministic HTTP returns, never a network send."""
from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from langchain_core.messages import HumanMessage

from edara.framework.domain.contracts import FrameworkError, ResourceScope
from edara.framework.domain.live import LiveRunConfig, RawModelResponse
from edara.framework.domain.workspace import AdmissionWait, Task
from edara.framework.profiles.live import preview, settings
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage import live_repository
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.run_repository import RunRepository
from edara.framework.storage.workspace import Workspace, dump
from test_live_profile import PARSER, public_case
from test_live_provider import config


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value

    def advance(self):
        self.value += 61


def live_workspace(tmp_path, monkeypatch, *, expensive=False, timeout_seconds=None, review_loop=False,
                   format_repairs=1, memory_contract=None):
    """Only the parser installation check is environmental; run creation is real."""
    models = config().models
    if timeout_seconds is not None:
        models = {role: model.model_copy(update={"timeout_seconds": timeout_seconds}) for role, model in models.items()}
    if expensive:
        models = {role: model.model_copy(update={
            "max_output_tokens": 16384,
            "pricing": model.pricing.model_copy(update={
                "input_microusd_per_million": 0,
                "cached_input_microusd_per_million": 0,
                "output_microusd_per_million": 1_000_000_000}),
            "parameters": {"max_tokens": 13000}}) for role, model in models.items()}
    frozen = LiveRunConfig.model_validate(preview(public_case(), models, PARSER)["config"])
    # Existing fixtures model a frozen legacy run; new memory integrations opt in.
    frozen = frozen.model_copy(update={"max_format_repairs_per_task": format_repairs,
                                      "memory_contract": memory_contract})
    def prepared_settings(cfg, parser):
        value = settings(cfg, parser)
        if not review_loop:
            value.pop("review_loop_contract", None)  # Explicit frozen legacy fixture; new-loop tests opt in.
        return {"status": "ready", "settings": value}
    monkeypatch.setattr(live_repository, "validate_live_configuration", prepared_settings)
    clock = Clock()
    workspace = Workspace.create(tmp_path / "workspace", clock=clock, mode="live")
    repo = live_repository.create_live_run(workspace, "shared-campaign", frozen, PARSER)
    return repo, frozen, clock


def install_sender(monkeypatch, *answers):
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        answer = answers[len(sent) - 1]
        if isinstance(answer, BaseException):
            raise answer
        content, finish, output_tokens = answer
        body = {"model": profile.model, "choices": [{"finish_reason": finish,
            "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": output_tokens,
                      "total_tokens": 100 + output_tokens}}
        return RawModelResponse(status_code=200, headers={"content-type": "application/json"},
            body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
            request_fingerprint=prepared.request_fingerprint)

    monkeypatch.setattr(live, "send_raw", send)
    return sent


async def forbidden_send():
    raise AssertionError("AsyncCalls must select the live recorded transport")


def invoke(calls, identity, *, task=None, role="policy", messages=None, output_limit=2048):
    task = task or calls.repository.root_task()
    model = calls.repository.live_config().models[role]
    return asyncio.run(calls.invoke(identity, task,
        messages or [HumanMessage(content="The explicit public research question")], [], forbidden_send,
        model_identity=f"edara-live:{model.profile_id}:{model.model}",
        output_limit=output_limit, parameters={}))


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement"])
def test_live_raw_restart_reuses_original_bytes_and_settles_once(tmp_path, monkeypatch, boundary):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, ('{"action":"stop","reason":"Insufficient evidence"}', "stop", 10))

    def crash(at, identity):
        if at == boundary:
            raise RuntimeError("controller exited at " + at)

    calls = AsyncCalls(repo, fault=crash)
    with pytest.raises(RuntimeError):
        invoke(calls, "original")
    first = calls.ledger.row("original")
    assert first["raw_response"] and first["send_count"] == 1
    reopened = ProposalRepository(Workspace(repo.workspace.root), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert invoke(recovered, "original").content.startswith('{"action":"stop"')
    assert invoke(recovered, "original").content.startswith('{"action":"stop"')
    assert len(sent) == 1
    assert recovered.ledger.summary()["spent_microusd"] == 140
    assert recovered.ledger.row("original")["reserved_microusd"] == 0


def evaluation_task(repo, role="judge_a"):
    """Persist a minimal spending authority, without fabricating a scientific Proposal.

    The base repository exercises ledger/account/scope authorization only; Proposal
    eligibility and its private packet gate are covered by separate evaluation tests.
    """
    authority = RunRepository(repo.workspace, repo.run_id)
    model = repo.live_config().models[role]
    task_id = repo.run_id + ":test-evaluation:" + role
    task = Task(task_id=task_id, run_id=repo.run_id, parent_task_id=repo.root_task().task_id,
        target_id="method", goal="Independently score a frozen fixture", role="reviewer",
        work_kind="external_evaluation", subject_id=role, allowed_capabilities=(), materials=(),
        budget_scope_id=task_id, account_id=model.account_id, rate_group=model.rate_group,
        resources=ResourceScope(max_model_calls=1, max_tool_calls=1, provider_mode="live", budget_usd=6))
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,1)",
            (task_id, "shared-campaign", repo.run_id + ":evaluation", 6_000_000))
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task_id, dump(task)))
    return authority, task


@pytest.mark.parametrize("scope,output_tokens", [("generation", 13000), ("evaluation", 4000)])
def test_live_campaign_sublimits_survive_new_run_and_restart(tmp_path, monkeypatch, scope, output_tokens):
    first, frozen, clock = live_workspace(tmp_path, monkeypatch, expensive=True)
    sent = install_sender(monkeypatch, ('{"result":"recorded"}', "stop", output_tokens))
    first_repo, task = (first, first.root_task()) if scope == "generation" else evaluation_task(first)
    role = "policy" if scope == "generation" else "judge_a"
    invoke(AsyncCalls(first_repo), "first", task=task, role=role, output_limit=output_tokens)
    # Reopen the same workspace and create a distinct run; neither resets its campaign.
    with first.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,stop_reason='Accounting fixture completed' WHERE run_id=?", (first.run_id,))
    clock.advance()
    second_workspace = Workspace(first.workspace.root, clock=clock)
    second = live_repository.create_live_run(second_workspace, "shared-campaign", frozen, PARSER)
    second_repo, task = (second, second.root_task()) if scope == "generation" else evaluation_task(second)
    with pytest.raises(AdmissionWait, match="cumulative scope"):
        invoke(AsyncCalls(second_repo), "second", task=task, role=role, output_limit=output_tokens)
    assert len(sent) == 1
    calls = AsyncCalls(second_repo)
    assert calls.ledger.row("second")["send_count"] == 0
    assert calls.ledger.row("second")["reserved_microusd"] == 0
    assert calls.ledger.summary()["spent_microusd"] == output_tokens * 1000
    with second.workspace.connection() as db:
        linked = {r[0] for r in db.execute("SELECT scope_id FROM operation_scopes WHERE operation_id='second'")}
        assert "campaign:shared-campaign:" + scope in linked
    # A generation reservation cannot eat the dedicated evaluation allowance.
    if scope == "generation":
        sent = install_sender(monkeypatch, ('{"score":3,"explanation":"Public fixture"}', "stop", 4000))
        judge_repo, judge = evaluation_task(second)
        invoke(AsyncCalls(judge_repo), "evaluation", task=judge, role="judge_a", output_limit=4000)
        assert len(sent) == 1
        assert AsyncCalls(judge_repo).ledger.summary()["spent_microusd"] == 17_000_000


def test_new_run_cannot_repartition_a_campaign_with_prior_spending(tmp_path, monkeypatch):
    first, frozen, clock = live_workspace(tmp_path, monkeypatch, expensive=True)
    sent = install_sender(monkeypatch, ('{"result":"recorded"}', "stop", 13000))
    invoke(AsyncCalls(first), "first", output_limit=13000)
    with first.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,stop_reason='Accounting fixture completed' WHERE run_id=?", (first.run_id,))
    clock.advance()
    changed = frozen.model_copy(update={"generation_limit_microusd": 25_000_000,
                                        "evaluation_limit_microusd": 5_000_000})
    # Configuration may be inspected, but its first send must not replace shared scopes.
    with pytest.raises(FrameworkError) as refusal:
        second = live_repository.create_live_run(first.workspace, "shared-campaign", changed, PARSER)
        invoke(AsyncCalls(second), "second", output_limit=13000)
    assert refusal.value.code == "identity_conflict"
    assert len(sent) == 1
    with first.workspace.connection() as db:
        assert db.execute("SELECT limit_microusd FROM scopes WHERE scope_id=?",
            ("campaign:shared-campaign:generation",)).fetchone()[0] == 24_000_000


def mock_http_sender(monkeypatch, handler):
    """Keep send_raw and invoke_live real; only socket I/O is substituted."""
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "dummy-fixture-value")
    client = httpx.AsyncClient
    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client(
        **{**kwargs, "transport": httpx.MockTransport(handler)}))


@pytest.mark.parametrize("error_type,not_sent", [
    (httpx.ConnectError, True), (httpx.ConnectTimeout, True),
    (httpx.WriteTimeout, False), (httpx.ReadError, False), (httpx.RemoteProtocolError, False),
])
def test_actual_live_call_releases_only_confirmed_pre_http_failures(tmp_path, monkeypatch, error_type, not_sent):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    calls, requests = AsyncCalls(repo), []

    async def handler(request):
        requests.append(request)
        row = calls.ledger.row("connection-failure")
        assert row["phase"] == "dispatching" and row["reserved_microusd"] > 0 and row["slot_active"]
        raise error_type("private-error-text https://private.invalid/fixture dummy-fixture-value", request=request)

    mock_http_sender(monkeypatch, handler)
    with pytest.raises(FrameworkError) as failure:
        invoke(calls, "connection-failure")
    assert failure.value.code == ("not_sent" if not_sent else "outcome_unknown")
    row = calls.ledger.row("connection-failure")
    assert len(requests) == row["send_count"] == 1
    assert row["phase"] == ("not_sent" if not_sent else "outcome_unknown")
    assert row["slot_active"] is (not not_sent)
    assert (row["reserved_microusd"] == 0) is not_sent
    assert row["cost_microusd"] is None and row["response"] is None
    assert "raw_response" not in row
    assert all(value not in row["diagnostic"] for value in ("private-error-text", "https://", "dummy-fixture-value"))
    with repo.workspace.connection() as db:
        events = db.execute("SELECT COUNT(*) FROM rate_events WHERE operation_id='connection-failure'").fetchone()[0]
    assert events == (0 if not_sent else 1)
    if not_sent:
        assert json.loads(row["diagnostic"]) == {"rule_version": "edara.connect-before-http/v1",
            "phase": "connect", "exception_class": error_type.__name__}
    else:
        with pytest.raises(FrameworkError) as resumed:
            invoke(calls, "connection-failure")
        assert resumed.value.code == "outcome_unknown" and len(requests) == 1


def test_whole_call_timeout_keeps_reservation_even_without_a_phase_error(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, timeout_seconds=.01)
    calls, requests = AsyncCalls(repo), []

    async def handler(request):
        requests.append(request)
        await asyncio.Event().wait()

    mock_http_sender(monkeypatch, handler)
    with pytest.raises(FrameworkError) as timed_out:
        invoke(calls, "overall-timeout")
    assert timed_out.value.code == "outcome_unknown"
    assert isinstance(timed_out.value.__cause__, TimeoutError)
    row = calls.ledger.row("overall-timeout")
    assert row["phase"] == "outcome_unknown" and row["reserved_microusd"] > 0 and row["slot_active"]
    assert row["send_count"] == len(requests) == 1 and row["cost_microusd"] is None
    with pytest.raises(FrameworkError) as resumed:
        invoke(calls, "overall-timeout")
    assert resumed.value.code == "outcome_unknown" and len(requests) == 1


def test_legacy_connect_error_text_cannot_reclassify_an_existing_unknown(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    calls = AsyncCalls(repo)
    old_diagnostic = "Model response unavailable after dispatch: ConnectError"
    sends = install_sender(monkeypatch, FrameworkError("outcome_unknown", old_diagnostic))
    with pytest.raises(FrameworkError):
        invoke(calls, "legacy-unknown")
    before = calls.ledger.row("legacy-unknown")
    assert before["reserved_microusd"] > 0 and before["slot_active"]
    recovered = AsyncCalls(ProposalRepository(Workspace(repo.workspace.root), repo.run_id))
    with pytest.raises(FrameworkError) as failure:
        invoke(recovered, "legacy-unknown")
    assert failure.value.code == "outcome_unknown" and len(sends) == 1
    assert recovered.ledger.row("legacy-unknown") == before

