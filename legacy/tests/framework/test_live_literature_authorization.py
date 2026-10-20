"""Goal query grants and cumulative live quotas; no external network or model calls.

Task grants are fixed initial fixtures. Every request and scientific source fact
then crosses the real shared ledger and repository transaction boundaries.
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from threading import Barrier

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RetrievalPolicy
from edara.framework.domain.workspace import AdmissionWait, Quote, Task
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.domain.live import RawModelResponse
from edara.framework.literature.authorization import authorize_query
from edara.framework.literature.parser import FixtureParser
from edara.framework.literature.service import LiteratureService
from edara.framework.providers.live_literature import authorized_candidates, identity_hashes, LiveLiteratureTransport
from edara.framework.providers.literature import normalize_search
from edara.framework.profiles.live import preview
from edara.framework.runtime.science import authorize as tool_authorize
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage import fulltexts
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_repository import create_science_run, CAPABILITIES
from edara.framework.storage.workspace import Workspace, dump
from test_live_profile import public_case, PARSER
from test_live_provider import config as model_config


PDF = b"%PDF-1.7\nExplicit offline live-transport fixture\n%%EOF"
QUOTE = Quote(mode="live", pricing_version="public-literature-zero-v1", cost_bound_microusd=0, token_bound=0)


def feed(title="Public study", identity="2601.10001v1"):
    return f'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>https://arxiv.org/abs/{identity}</id><title>{title}</title><summary>Source conditions.</summary>
<link title="pdf" type="application/pdf" href="https://arxiv.org/pdf/{identity}"/></entry></feed>'''


def repository(tmp_path, *, retrieval=None, query_scope="goal"):
    policy = retrieval or RetrievalPolicy()
    public = public_case("Public question about mechanisms, applicability and limitations")
    result = preview(public, model_config().models, PARSER, retrieval=policy)
    assert result["status"] == "ready"
    settings = deepcopy(result["settings"])
    settings["query_scope"] = query_scope
    workspace = Workspace.create(tmp_path / "workspace", mode="live")
    workspace.create_campaign("campaign", 30_000_000)
    fulltexts.configure(workspace, "campaign", policy.max_searches, policy.max_sources)
    for account in ("fixture-account", "literature:arxiv", "literature:crossref", "literature:pdf"):
        workspace.configure_account(account)
    repo = create_science_run(workspace, "explicit-live-input", "campaign", "fixture-account", settings=settings)
    with workspace.transaction() as db:
        db.execute("INSERT INTO live_configs VALUES (?,?)", (repo.run_id, dump(result["config"])))
    return repo


def grant(repo, identity, *, max_searches=None, max_sources=None):
    task = Task(task_id=repo.run_id + ":" + identity, run_id=repo.run_id,
        parent_task_id=repo.root_task().task_id, target_id="method", goal=repo.runtime_settings()["question"],
        role="evidence", work_kind="acquire", allowed_capabilities=CAPABILITIES["acquire"], materials=(),
        budget_scope_id=repo.run_id + ":target:method", account_id="fixture-account", package_id=identity + ":package")
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
        package = repo._make_package(db, task, repo._question(db, "method"))
        updates = {}
        if max_searches is not None: updates["max_searches"] = max_searches
        if max_sources is not None: updates["max_sources"] = max_sources
        package = package.model_copy(update=updates)
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, package.package_id, task.task_id, dump(package)))
    return task


class Transport:
    def __init__(self, raw=None):
        self.raw = raw or feed()
        self.search_calls, self.fetch_calls = 0, 0

    async def search(self, provider, query):
        self.search_calls += 1
        return {"payload": {"provider": provider, "query": query, "raw": self.raw},
                "raw_http": [{"body_base64": base64.b64encode(self.raw.encode()).decode()}], "cost_microusd": 0}

    async def fetch(self, source_id, url):
        self.fetch_calls += 1
        return {"payload": {"source_id": source_id, "requested_url": url, "final_url": url, "redirects": [],
                "content_type": "application/pdf", "status": "ok", "body_base64": base64.b64encode(PDF).decode(),
                "sha256": hashlib.sha256(PDF).hexdigest()},
                "raw_http": [{"body_base64": base64.b64encode(PDF).decode()}], "cost_microusd": 0}


def service(repo, transport=None):
    return LiteratureService(repo, AsyncCalls(repo), transport or Transport(),
        FixtureParser({PDF: "Mechanism definition.\n\nOriginal conditions.\n\nLimitations remain explicit."}))


def prepared_request(provider, query):
    return {"provider_mode": "live", "request": {"provider": provider, "query": query}}


def test_goal_query_reformulation_uses_one_grant_at_tool_service_and_storage(tmp_path):
    repo = repository(tmp_path)
    task = grant(repo, "worker")
    query = "A discriminating alternative explanation with no shared seed-title tokens"
    package = repo.package(task)
    assert query not in package.query_terms
    authorize_query(package, "arxiv", query)
    tool_authorize(task, repo, "search", {"provider": "arxiv", "query": query})
    transport = Transport()
    result = asyncio.run(service(repo, transport).search(task, "query-reformulation", "arxiv", query))
    assert result["query"] == query and result["status"] == "ok"
    assert repo.inspect("search")[0] == result
    row = ResourceLedger(repo).row("query-reformulation")
    assert row["request"]["provider_mode"] == "live" and row["cost_microusd"] == 0
    assert "simulation_cost_microusd" not in row["response"]
    assert transport.search_calls == 1


@pytest.mark.parametrize("provider,query", [("openalex", "query"), ("arxiv", ""), ("arxiv", "x" * 2049), ("arxiv", "hidden\x00query")])
def test_all_layers_reject_unapproved_or_unbounded_queries_before_send(tmp_path, provider, query):
    repo = repository(tmp_path)
    task, transport = grant(repo, "worker"), Transport()
    with pytest.raises(FrameworkError):
        tool_authorize(task, repo, "search", {"provider": provider, "query": query})
    with pytest.raises(FrameworkError):
        asyncio.run(service(repo, transport).search(task, "bad-service", provider, query))
    with pytest.raises(FrameworkError):
        ResourceLedger(repo).prepare("bad-ledger", task, prepared_request(provider, query), QUOTE, kind="search")
    assert not ResourceLedger(repo).rows() and transport.search_calls == 0


def test_exact_scope_keeps_fake_style_literal_query_authorization(tmp_path):
    repo = repository(tmp_path, query_scope="exact")
    task = grant(repo, "worker")
    allowed = repo.package(task).query_terms[0]
    authorize_query(repo.package(task), "arxiv", allowed)
    with pytest.raises(FrameworkError):
        authorize_query(repo.package(task), "arxiv", allowed + " renamed")
    package = repo.package(task).model_copy(update={"query_scope": "goal", "target_id": "another-target"})
    with pytest.raises(FrameworkError):
        authorize_query(package, "arxiv", "query")


def test_forbidden_raw_candidate_cannot_reappear_during_storage_normalization(tmp_path):
    raw = feed("A source forbidden for this run")
    excluded = normalize_search("arxiv", raw)[0]
    policy = RetrievalPolicy(forbidden_identity_hashes=tuple(identity_hashes(excluded)))
    repo, transport = repository(tmp_path, retrieval=policy), Transport(raw)
    task = grant(repo, "worker")
    found = asyncio.run(service(repo, transport).search(task, "filtered", "arxiv", "locate source identity"))
    assert found["candidates"] == [] and found["status"] == "empty"
    with pytest.raises(FrameworkError) as injected:
        repo.record_search(task, "filtered", (excluded,))
    assert injected.value.code == "unbound_response"
    raw_record = ResourceLedger(repo).row("filtered")["response"]
    assert raw_record["payload"]["raw"] == raw
    assert base64.b64decode(raw_record["raw_http"][0]["body_base64"]) == raw.encode()
    assert "A source forbidden" not in json.dumps(repo.inspect("search"))


def test_search_operation_quota_is_atomic_across_tasks_and_idempotent(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(max_searches=1))
    tasks = (grant(repo, "worker-a", max_searches=2), grant(repo, "worker-b", max_searches=2))
    barrier = Barrier(2)
    def prepare(index):
        barrier.wait()
        try:
            ResourceLedger(repo).prepare(f"contender-{index}", tasks[index], prepared_request("arxiv", "source query"), QUOTE, kind="search")
            return index
        except FrameworkError as error:
            assert error.code == "resource_limit"
            return None
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(prepare, (0, 1)))
    winners = [outcome for outcome in outcomes if outcome is not None]
    assert len(winners) == 1
    winner = winners[0]
    ResourceLedger(repo).prepare(f"contender-{winner}", tasks[winner], prepared_request("arxiv", "source query"), QUOTE, kind="search")
    assert len(ResourceLedger(repo).rows()) == 1


def test_fulltext_quota_precedes_http_and_same_receipt_does_not_reconsume_it(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(max_sources=1))
    task, transport = grant(repo, "worker", max_sources=3), Transport()
    tool = service(repo, transport)
    found = asyncio.run(tool.search(task, "lookup", "arxiv", "source identity"))
    first = asyncio.run(tool.acquire(task, "fetch-once", found["search_id"], 0))
    again = asyncio.run(tool.acquire(task, "fetch-once", found["search_id"], 0))
    assert again == first and first["status"] == "parsed"
    assert transport.fetch_calls == 1
    with pytest.raises(AdmissionWait):
        asyncio.run(tool.acquire(task, "renamed-fetch", found["search_id"], 0))
    assert transport.fetch_calls == 1
    assert len(repo.inspect("document")) == 1
    assert ResourceLedger(repo).row("renamed-fetch")["phase"] == "prepared"
    assert ResourceLedger(repo).summary()["retrieval"]["completed_unique"] == 1


def test_saved_fetch_failures_duplicates_and_capture_recovery_use_content_quota(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(max_sources=2))
    task = grant(repo, "worker", max_sources=4)
    other_pdf = PDF.replace(b"Explicit offline", b"Second complete")

    class SequenceTransport(Transport):
        async def fetch(self, source_id, url):
            result = await super().fetch(source_id, url)
            if self.fetch_calls == 1:
                result["payload"]["status"] = "fetch_failed"
            if self.fetch_calls == 4:
                result["payload"].update(body_base64=base64.b64encode(other_pdf).decode(),
                    sha256=hashlib.sha256(other_pdf).hexdigest())
            return result

    transport = SequenceTransport()
    tool = LiteratureService(repo, AsyncCalls(repo), transport,
        FixtureParser({PDF: "Original conditions.", other_pdf: "Different conditions."}))
    found = asyncio.run(tool.search(task, "lookup", "arxiv", "source identity"))
    first = asyncio.run(tool.acquire(task, "failed-fetch", found["search_id"], 0))
    assert first["status"] == "fetch_failed"
    assert ResourceLedger(repo).summary()["retrieval"]["used"] == 0

    def crash(boundary, identity):
        if boundary == "after_response_saved":
            raise RuntimeError("Captured bytes survived controller exit")
    tool.calls = AsyncCalls(repo, fault=crash)
    with pytest.raises(RuntimeError):
        asyncio.run(tool.acquire(task, "captured", found["search_id"], 0))
    assert ResourceLedger(repo).summary()["retrieval"]["pending"] == 1
    tool.calls = AsyncCalls(repo)
    assert asyncio.run(tool.acquire(task, "captured", found["search_id"], 0))["status"] == "parsed"
    assert transport.fetch_calls == 2
    saved = ResourceLedger(repo).row("captured")
    assert asyncio.run(tool.acquire(task, "same-pdf", found["search_id"], 0))["status"] == "parsed"
    assert ResourceLedger(repo).summary()["retrieval"]["completed_unique"] == 1
    assert asyncio.run(tool.acquire(task, "different-pdf", found["search_id"], 0))["status"] == "parsed"
    counts = ResourceLedger(repo).summary()["retrieval"]
    assert counts["completed_unique"] == 2 and counts["pending"] == 0
    assert ResourceLedger(repo).row("captured") == saved
    assert ResourceLedger(repo).summary()["spent_microusd"] == 0
    assert transport.fetch_calls == 4
    assert len(repo.inspect("document")) == 2


def test_failed_candidate_does_not_exhaust_metadata_registration_before_fulltext(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(max_sources=1))
    task = grant(repo, "worker")
    class FailedFirst(Transport):
        async def fetch(self, source_id, url):
            result = await super().fetch(source_id, url)
            if self.fetch_calls == 1:
                result["payload"]["status"] = "fetch_failed"
            return result
    transport = FailedFirst()
    tool = service(repo, transport)
    first = asyncio.run(tool.search(task, "first-search", "arxiv", "first source"))
    assert asyncio.run(tool.acquire(task, "failed-first", first["search_id"], 0))["status"] == "fetch_failed"
    transport.raw = feed("Different public study", "2601.10002v1")
    second = asyncio.run(tool.search(task, "second-search", "arxiv", "second source"))
    assert asyncio.run(tool.acquire(task, "complete-second", second["search_id"], 0))["status"] == "parsed"
    assert len(repo.inspect("source")) == 2
    assert ResourceLedger(repo).summary()["retrieval"]["completed_unique"] == 1


def test_live_ledger_atomically_claims_last_fulltext_slot_and_unknown_cannot_resend(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(max_sources=1))
    tasks = (grant(repo, "worker-a"), grant(repo, "worker-b"))
    transport = Transport()
    tool = service(repo, transport)
    for index, task in enumerate(tasks):
        found = asyncio.run(tool.search(task, f"lookup-{index}", "arxiv", "source identity"))
        from edara.framework.domain.science import SourceCandidate
        candidate = SourceCandidate.model_validate(found["candidates"][0])
        source = repo.add_source(task, candidate, found["search_id"])
        ResourceLedger(repo).prepare(f"fetch-{index}", task,
            {"provider_mode": "live", "request": {"source_id": source.source_id, "url": candidate.pdf_url}},
            QUOTE, kind="fetch")
    barrier = Barrier(2)
    def claim(index):
        barrier.wait(timeout=10)
        return ResourceLedger(repo).claim(f"fetch-{index}").status
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, (0, 1)))
    assert sorted(results) == ["granted", "waiting"]
    winner = results.index("granted")
    ledger = ResourceLedger(repo)
    ledger.unknown(f"fetch-{winner}", "Response was not saved after a possibly sent fetch")
    before = ledger.row(f"fetch-{winner}")
    assert ledger.claim(f"fetch-{winner}").status == "unknown"
    with pytest.raises(FrameworkError) as repeated_unknown:
        ledger.claim(f"fetch-{1-winner}")
    assert repeated_unknown.value.code == "prior_unknown_request"
    assert ledger.row(f"fetch-{winner}") == before
    assert before["send_count"] == 1 and before["slot_active"]
    assert ledger.summary()["retrieval"]["pending"] == 1
    assert transport.fetch_calls == 0


def test_live_factory_uses_explicit_docling_without_fixture_profile_lookup(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    import edara.framework.profiles.literature as profiles
    import edara.framework.literature.parser as parser_module
    invocations = []
    def parser(**kwargs):
        invocations.append(kwargs)
        return object()
    monkeypatch.setattr(parser_module, "DoclingParser", parser)
    monkeypatch.setattr(profiles, "profile", lambda name: (_ for _ in ()).throw(AssertionError("No synthetic profile")))
    actual = profiles.service(repo, AsyncCalls(repo))
    assert isinstance(actual.transport, LiveLiteratureTransport)
    assert invocations[0]["resources_sha256"] == PARSER["resources_sha256"]
    assert invocations[0]["workspace"] == repo.root
    package = repo.package(grant(repo, "limits"))
    assert package.query_scope == "goal" and package.max_searches == 12 and package.max_sources == 15
    assert package.output_token_limit == model_config().models["evidence"].parameters["max_tokens"]
    assert package.output_token_limit != 2000


def test_explicit_proposal_settings_never_resolve_a_fixture_profile(tmp_path, monkeypatch):
    from edara.framework.storage.proposal_repository import create_proposal_run
    import edara.framework.profiles.proposal as proposals
    import edara.framework.profiles.literature as literature
    value = preview(public_case(), model_config().models, PARSER)
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 30_000_000)
    workspace.configure_account("fixture-account")
    def forbidden(*args): raise AssertionError("Explicit settings cannot read a synthetic profile")
    monkeypatch.setattr(proposals, "profile", forbidden)
    monkeypatch.setattr(literature, "profile", forbidden)
    repo = create_proposal_run(workspace, "explicit-public-case", "campaign", "fixture-account", settings=value["settings"])
    assert repo.runtime_settings()["question"] == public_case()["topic"]
    assert repo.runtime_settings()["live"] is True


def test_live_science_dispatch_binds_role_account_and_explicit_64_call_authorization(tmp_path, monkeypatch):
    from langchain_core.messages import HumanMessage
    from edara.framework.providers import live
    repo = repository(tmp_path)
    config = repo.live_config()
    models = dict(config.models)
    models["evidence"] = models["evidence"].model_copy(update={"account_id": "evidence-account", "rate_group": "evidence-rate"})
    config = config.model_copy(update={"models": models})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE live_configs SET data=? WHERE run_id=?", (dump(config), repo.run_id))
    observation = repo.observe()
    draft = DecisionDraft(action="dispatch", role="evidence", work_kind="acquire", targets=("method",),
                          reason="Acquire source-bound evidence for this public question")
    prompt = HumanMessage(content=json.dumps({"role": "policy", "goal": repo.root_task().goal,
        "round_index": 0, "observation": observation.model_dump(mode="json"), "legal_actions": repo.legal_actions(observation)}))
    async def send(prepared, profile):
        value = {"model": profile.model, "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": draft.model_dump_json()}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4}}
        return RawModelResponse(status_code=200, headers={}, body_base64=base64.b64encode(json.dumps(value).encode()).decode(),
                                request_fingerprint=prepared.request_fingerprint)
    monkeypatch.setattr(live, "send_raw", send)
    profile = config.models["policy"]
    calls = AsyncCalls(repo)
    asyncio.run(calls.invoke("recorded-policy", repo.root_task(), [prompt], [], None,
        model_identity=f"edara-live:{profile.profile_id}:{profile.model}", output_limit=2048))
    decision = repo.decide(0, draft, observation, "recorded-policy")
    task = repo.task(decision.task_ids[0])
    assert task.account_id == "evidence-account" and task.rate_group == "evidence-rate"
    assert task.resources.provider_mode == "live"
    assert task.resources.max_model_calls == task.resources.max_tool_calls == 64
    assert task.resources.budget_usd == 24
    assert task.budget_scope_id == repo.run_id + ":target:method"
