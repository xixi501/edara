"""Real live ledger transactions with deterministic HTTP returns, never a network send."""
from __future__ import annotations

import asyncio
import base64
import json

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


def live_workspace(tmp_path, monkeypatch, *, expensive=False):
    """Only the parser installation check is environmental; run creation is real."""
    models = config().models
    if expensive:
        models = {role: model.model_copy(update={
            "max_output_tokens": 16384,
            "pricing": model.pricing.model_copy(update={
                "input_microusd_per_million": 0,
                "cached_input_microusd_per_million": 0,
                "output_microusd_per_million": 1_000_000_000}),
            "parameters": {"max_tokens": 13000}}) for role, model in models.items()}
    frozen = LiveRunConfig.model_validate(preview(public_case(), models, PARSER)["config"])
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda cfg, parser: {
        "status": "ready", "settings": settings(cfg, parser)})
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

