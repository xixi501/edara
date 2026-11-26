"""Phase 1 Track B Gate #1 async concurrency tests and micro-benchmarks (offline)."""
from __future__ import annotations

import asyncio
import gc
import json
import time

import httpx
import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.scout.sources import ArxivSearchClient
from edara.framework.policy import research_scope
from edara.framework.providers import live as providers_live
from edara.framework.providers.registry import ProviderRegistry
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.policy import LIGHT_POLICY
from edara.framework.research.reviews import (
    PANEL_RESILIENCE_PROTOCOL,
    Reviewer,
    create_bundle,
    evaluate_bundle,
    get_bundle,
    run_bundle,
)
from edara.framework.scout.sources import (
    AsyncMultiSearchClient,
    CrossrefClient,
    OpenAlexClient,
    SemanticScholarClient,
)
from tests.framework.test_execution_operations import FIXTURE_OUTPUT, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_recovery import _live_suite
from tests.framework.test_research_reviews import _inputs


ARXIV_HIT_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query</title>
  <entry>
    <id>https://arxiv.org/abs/2501.00001v1</id>
    <title>Concurrent Asynchronous Literature Triage</title>
    <summary>Non-blocking search transport fixture.</summary>
    <published>2025-01-01T00:00:00Z</published>
    <author><name>Ada Lovelace</name></author>
  </entry>
</feed>"""

ARXIV_EMPTY_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query</title>
</feed>"""


def test_run_bundle_3_seat_wal_async_concurrency_wall_clock(tmp_path, monkeypatch):
    """Gate #1: 3 x 0.3s delayed mock send_raw seats finish in < 0.55s with 0 SQLITE_BUSY."""
    db = Database(tmp_path / "research.db")
    sent_fingerprints: list[str] = []

    async def delayed_send(prepared, profile):
        await asyncio.sleep(0.30)
        sent_fingerprints.append(prepared.request_fingerprint)
        request = json.loads(prepared.body["messages"][-1]["content"])
        output = FakeStageClient(db).response(request)
        return _raw(prepared, content=json.dumps(output), model=profile.model)

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-async-fixture")
    monkeypatch.setattr(providers_live, "send_raw", delayed_send)

    try:
        for policy_mode in ("light", "resilient"):
            sub_db_path = tmp_path / f"{policy_mode}.db"
            sub_db = Database(sub_db_path)
            try:
                assert sub_db.fetchone("PRAGMA busy_timeout")["timeout"] == 30000
                reviewers = _live_suite(sub_db)
                _, packet, binding, policy = _inputs(sub_db, stage="proposal", reviewers=reviewers)
                policy.update(mode="live", budget_microusd=200_000, author_model_family="author-fixture")
                if policy_mode == "light":
                    policy["policy_version"] = LIGHT_POLICY
                    binding["policy_version"] = LIGHT_POLICY
                else:
                    policy["panel_resilience"] = PANEL_RESILIENCE_PROTOCOL
                bundle_id = create_bundle(
                    sub_db.conn, binding=binding, packet=packet, stage="proposal", policy=policy
                )
                sent_fingerprints.clear()
                with execution_scope(sub_db, kind="review", budget_microusd=200_000):
                    t0 = time.monotonic()
                    result = run_bundle(sub_db, bundle_id, reviewers)
                    elapsed = time.monotonic() - t0
                assert result["status"] == "pass"
                assert len(sent_fingerprints) == 3
                assert elapsed < 0.55, f"{policy_mode} run_bundle took {elapsed:.3f}s (expected < 0.55s)"
                attempts = get_bundle(sub_db.conn, bundle_id)["attempts"]
                assert len(attempts) == 3 and all(a["status"] == "complete" for a in attempts)
                assert sub_db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 3
                assert evaluate_bundle(sub_db.conn, bundle_id)["status"] == "pass"
            finally:
                sub_db.close()
    finally:
        db.close()


def test_async_multi_search_client_4_source_concurrency():
    """Gate #1: 4-source AsyncMultiSearchClient with 0.25s async mock delays finishes in ~max(t_i)."""

    def make_delayed_transport(payload_bytes: bytes, delay: float = 0.25):
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(delay)
            return httpx.Response(200, content=payload_bytes, request=request)

        return httpx.MockTransport(handler)

    s2_body = json.dumps({
        "data": [{"paperId": "s2-1", "title": "S2 Paper", "authors": [{"name": "A"}], "year": 2025,
                  "url": "https://www.semanticscholar.org/paper/s2-1", "externalIds": {"ArXiv": "2501.00001"}}]
    }).encode()
    oa_body = json.dumps({
        "results": [{"id": "https://openalex.org/W1", "title": "OA Paper", "authorships": [],
                     "publication_year": 2025, "abstract_inverted_index": {"Async": [0], "search": [1]}}]
    }).encode()
    cr_body = json.dumps({
        "status": "ok",
        "message": {"items": [{"DOI": "10.1000/cr1", "title": ["CR Paper"],
                               "URL": "https://doi.org/10.1000/cr1", "issued": {"date-parts": [[2025]]}}]}
    }).encode()

    multi = AsyncMultiSearchClient([
        ArxivSearchClient(transport=make_delayed_transport(ARXIV_HIT_XML, 0.25), min_interval_seconds=0),
        SemanticScholarClient(transport=make_delayed_transport(s2_body, 0.25), min_interval_seconds=0),
        OpenAlexClient(transport=make_delayed_transport(oa_body, 0.25), min_interval_seconds=0),
        CrossrefClient(transport=make_delayed_transport(cr_body, 0.25), min_interval_seconds=0),
    ])

    t0 = time.monotonic()
    works = asyncio.run(multi.asearch("async retrieval systems", max_results=2))
    elapsed = time.monotonic() - t0

    assert len(works) == 4
    assert {w.source for w in works} == {"arxiv", "semantic_scholar", "openalex", "crossref"}
    assert [r["status"] for r in multi.source_results] == ["done", "done", "done", "done"]
    assert len(multi.last_receipts) == 4
    assert elapsed < 0.45, f"4-source AsyncMultiSearchClient took {elapsed:.3f}s (expected ~0.25s, < 0.45s)"


def test_arxiv_adaptive_queries_and_nonblocking_rate_bucket():
    """ArxivSearchClient issues primary query only on hit, fallback only on 0 hits, and throttles non-blockingly."""
    seen_queries_hit: list[str] = []

    async def hit_handler(request: httpx.Request) -> httpx.Response:
        seen_queries_hit.append(request.url.params["search_query"])
        return httpx.Response(200, content=ARXIV_HIT_XML, request=request)

    arxiv_hit = ArxivSearchClient(transport=httpx.MockTransport(hit_handler), min_interval_seconds=0)
    works = asyncio.run(arxiv_hit.asearch("adaptive sparse retrieval"))
    assert len(works) == 1
    assert len(seen_queries_hit) == 1  # Primary query hit -> no fallback variant issued.

    seen_queries_miss: list[str] = []

    async def miss_handler(request: httpx.Request) -> httpx.Response:
        seen_queries_miss.append(request.url.params["search_query"])
        return httpx.Response(200, content=ARXIV_EMPTY_XML, request=request)

    arxiv_miss = ArxivSearchClient(transport=httpx.MockTransport(miss_handler), min_interval_seconds=0)
    works_miss = asyncio.run(arxiv_miss.asearch("adaptive sparse retrieval"))
    assert works_miss == []
    assert len(seen_queries_miss) == 2  # 0 hits -> fallback variant issued.

    # Non-blocking token bucket: 2 concurrent calls on same ArxivSearchClient serialize cleanly at min_interval.
    bucket_client = ArxivSearchClient(transport=httpx.MockTransport(hit_handler), min_interval_seconds=0.15)

    async def run_two():
        t0 = time.monotonic()
        await asyncio.gather(
            bucket_client.asearch("alpha beta"),
            bucket_client.asearch("gamma delta"),
        )
        return time.monotonic() - t0

    elapsed = asyncio.run(run_two())
    assert elapsed >= 0.14


def test_provider_registry_reuses_within_loop_and_isolates_closed_loops():
    """ProviderRegistry reuses httpx.AsyncClient per (loop, timeout) and never reuses closed loops."""
    registry = ProviderRegistry()
    created_clients: list[httpx.AsyncClient] = []
    real_async_client = httpx.AsyncClient

    def counting_client(*args, **kwargs):
        c = real_async_client(*args, **kwargs)
        created_clients.append(c)
        return c

    async def same_loop_check():
        c1 = registry.get_client(timeout=15.0, client_factory=counting_client)
        c2 = registry.get_client(timeout=15.0, client_factory=counting_client)
        c3 = registry.get_client(timeout=30.0, client_factory=counting_client)
        assert c1 is c2
        assert c3 is not c1
        assert len(created_clients) == 2
        await registry.aclose()
        assert c1.is_closed and c3.is_closed
        return c1

    first_client = asyncio.run(same_loop_check())
    gc.collect()

    async def second_loop_check():
        c4 = registry.get_client(timeout=15.0, client_factory=counting_client)
        assert c4 is not first_client
        assert not c4.is_closed
        await registry.aclose()

    asyncio.run(second_loop_check())
    assert len(created_clients) == 3

    # Verify stale closed-loop entries without explicit aclose() are also evicted automatically.
    registry2 = ProviderRegistry()
    loop_refs: list[httpx.AsyncClient] = []

    async def leak_loop():
        loop_refs.append(registry2.get_client(timeout=10.0))

    asyncio.run(leak_loop())
    assert registry2.prune_closed() == 1
    assert registry2.pool_size == 0


def test_live_model_client_acomplete_json_and_scope_parallel_workers(tmp_path, monkeypatch):
    """LiveModelClient.acomplete_json uses non-blocking send_raw, and parallel_workers removes min(3) cap."""
    assert research_scope.parallel_workers({}) == 6
    assert research_scope.parallel_workers({"max_parallel_tasks": 8}) == 8
    assert research_scope.parallel_workers(
        {"max_parallel_tasks": 8, "account_limits": {"acct": {"concurrent": 4}}}
    ) == 4

    db = Database(tmp_path / "research.db")
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-async-client")

    seen_calls = []

    async def mock_send(prepared, cfg, **kwargs):
        seen_calls.append(kwargs)
        await asyncio.sleep(0.05)
        return _raw(prepared, content=json.dumps({"answer": "async-ok"}), model=cfg.model)

    monkeypatch.setattr(providers_live, "send_raw", mock_send)

    try:
        client = LiveModelClient(db, profile, budget_microusd=100_000, phase="test")
        with execution_scope(db, kind="fixture", budget_microusd=100_000, config={"model": profile.model_dump(mode="json")}):
            _job(db, "model-job")
            result = asyncio.run(
                client.acomplete_json(
                    "sys",
                    "user",
                    job_id="model-job",
                    kind="fixture",
                    output_contract=FIXTURE_OUTPUT,
                )
            )
            assert result == {"answer": "async-ok"}
            assert seen_calls == [{"client": None, "skip_verify": True}]
    finally:
        db.close()


def test_send_raw_reuses_pooled_client_and_supports_skip_verify(monkeypatch):
    """providers.live.send_raw pools httpx.AsyncClient per event loop via ProviderRegistry."""
    from edara.framework.providers.live import prepare_call
    from edara.framework.providers.registry import reset_provider_registry
    from langchain_core.messages import HumanMessage, SystemMessage

    reset_provider_registry()
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-pool-key")
    prepared = prepare_call(profile, [SystemMessage(content="s"), HumanMessage(content="u")], [], output_limit=256)

    created_clients = []
    real_async_client = httpx.AsyncClient

    from tests.framework.test_p1a_max_capacity import Body

    class FakeTransport(httpx.MockTransport):
        def __init__(self, **kwargs):
            body = {
                "model": profile.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":"ok"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            }
            super().__init__(lambda request: httpx.Response(200, stream=Body(json.dumps(body).encode())))

    def recording_client(*args, **kwargs):
        c = real_async_client(*args, **kwargs)
        created_clients.append(c)
        return c

    monkeypatch.setattr(providers_live.httpx, "AsyncHTTPTransport", FakeTransport)
    monkeypatch.setattr(providers_live.httpx, "AsyncClient", recording_client)

    try:
        async def run_three():
            r1 = await providers_live.send_raw(prepared, profile, skip_verify=True)
            r2 = await providers_live.send_raw(prepared, profile, skip_verify=True)
            r3 = await providers_live.send_raw(prepared, profile, skip_verify=False)
            assert r1.status_code == r2.status_code == r3.status_code == 200

        asyncio.run(run_three())
        assert len(created_clients) == 1
    finally:
        reset_provider_registry()


def test_run_live_seats_3phase_completes_phase3_with_empty_deferred_recovery(tmp_path, monkeypatch):
    """Regression (Major #1): normal live review seats finish in Phase 3 via process_captured with deferred_recovery == []."""
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution import output as execution_output
    from edara.framework.research import reviews as research_reviews

    db = Database(tmp_path / "research.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-phase3-fixture")

    async def ok_send(prepared, profile):
        request = json.loads(prepared.body["messages"][-1]["content"])
        output = FakeStageClient(db).response(request)
        return _raw(prepared, content=json.dumps(output), model=profile.model)

    monkeypatch.setattr(providers_live, "send_raw", ok_send)

    process_captured_calls: list[tuple[str, str]] = []
    process_captured_errors: list[Exception] = []
    real_process_captured = execution_output.process_captured

    def spy_process_captured(conn, operation_id, *, job_id):
        try:
            receipt = real_process_captured(conn, operation_id, job_id=job_id)
            process_captured_calls.append((operation_id, job_id))
            return receipt
        except Exception as exc:
            process_captured_errors.append(exc)
            raise

    deferred_processed_calls: list[str] = []
    real_processed = LiveModelClient._processed

    def spy_processed(self, operations, operation_id, *, job_id, kind):
        deferred_processed_calls.append(operation_id)
        return real_processed(self, operations, operation_id, job_id=job_id, kind=kind)

    deferred_ref_calls: list[str] = []
    real_validate_or_complete = research_reviews._validate_or_complete_references

    def spy_validate_or_complete(*args, **kwargs):
        deferred_ref_calls.append(kwargs.get("job_id", ""))
        return real_validate_or_complete(*args, **kwargs)

    monkeypatch.setattr(execution_output, "process_captured", spy_process_captured)
    monkeypatch.setattr(LiveModelClient, "_processed", spy_processed)
    monkeypatch.setattr(research_reviews, "_validate_or_complete_references", spy_validate_or_complete)

    try:
        reviewers = _live_suite(db)
        _, packet, binding, policy = _inputs(db, stage="proposal", reviewers=reviewers)
        policy.update(mode="live", budget_microusd=200_000, policy_version=LIGHT_POLICY, author_model_family="author-fixture")
        binding["policy_version"] = LIGHT_POLICY
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

        with execution_scope(db, kind="review", budget_microusd=200_000):
            result = run_bundle(db, bundle_id, reviewers)

        assert result["status"] == "pass"
        assert len(process_captured_calls) == 3
        assert not any(
            isinstance(err, FrameworkError) and err.code == "output_not_processed"
            for err in process_captured_errors
        )
        assert process_captured_errors == []
        # deferred_recovery == [] -> neither LiveModelClient._processed nor _validate_or_complete_references runs.
        assert deferred_processed_calls == []
        assert deferred_ref_calls == []
        structured_rows = db.fetchall(
            "SELECT json_extract(result_json,'$.operation_id') AS operation_id, "
            "json_extract(result_json,'$.status') AS status, "
            "json_extract(result_json,'$.processor_version') AS processor_version "
            "FROM execution_commands WHERE kind='operation_processing' "
            "AND json_extract(result_json,'$.status')='valid' "
            "AND json_extract(result_json,'$.processor_version') LIKE 'structured-output-processing/%'"
        )
        assert len(structured_rows) == 3
        attempts = get_bundle(db.conn, bundle_id)["attempts"]
        assert len(attempts) == 3 and all(a["status"] == "complete" for a in attempts)
    finally:
        db.close()


@pytest.mark.parametrize("halt_stage", ["pre_validate_require_job", "post_claim_sibling"])
def test_run_bundle_retry_fatal_error_halts_without_dispatching_seat0(tmp_path, monkeypatch, halt_stage):
    """Regression (Major #2 + Iter 3): retry-loop fatal_error settles claimed unsent seats as not_sent, releases gates, and recovers cleanly."""
    from copy import deepcopy
    import sqlite3

    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution import context as exec_context, shared_capacity
    from edara.framework.providers import resilience as model_recovery
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeControlError, RuntimeService
    from edara.framework.research.reviews import recover_bundle

    db = Database(tmp_path / f"retry-{halt_stage}.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-retry-halt-fixture")
    sent_calls: list[str] = []

    async def not_sent_send(prepared, profile):
        sent_calls.append(prepared.request_fingerprint)
        raise FrameworkError(
            "not_sent",
            json.dumps({
                "rule_version": "edara.connect-before-http/v1",
                "phase": "connect",
                "exception_class": "ConnectError",
            }),
        )

    monkeypatch.setattr(providers_live, "send_raw", not_sent_send)

    try:
        reviewers = _live_suite(db)
        registry_path = (tmp_path / f"registry-{halt_stage}.db").resolve()
        queue = shared_capacity.SharedCapacity(registry_path)
        queue.register({
            "accounts": [{
                "account_id": reviewers[0].client.profile.account_id,
                "base_url": reviewers[0].client.profile.base_url,
                "credential_env": reviewers[0].client.profile.credential_env,
                "capacity": 6,
            }],
            "resources": [],
        })
        gate_binding = {"batch_id": "test-batch", "entry_id": "entry-0", "registry_path": str(registry_path)}
        gate_alias = "account:" + reviewers[0].client.profile.account_id
        monkeypatch.setattr(shared_capacity, "model_gate", lambda conn, job_id, profile: (queue, gate_binding, [gate_alias]))

        _, packet, binding, policy = _inputs(db, stage="proposal", reviewers=reviewers)
        policy.update(mode="live", budget_microusd=200_000, policy_version=LIGHT_POLICY, author_model_family="author-fixture")
        binding["policy_version"] = LIGHT_POLICY
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

        seat0_job_id = "job-rra-" + __import__("hashlib").sha256(
            json.dumps([bundle_id, "reviewer", reviewers[0].reviewer_id], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]
        seat1_job_id = "job-rra-" + __import__("hashlib").sha256(
            json.dumps([bundle_id, "reviewer", reviewers[1].reviewer_id], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]

        real_claim = OperationService.claim
        if halt_stage == "pre_validate_require_job":
            real_require_job = exec_context.require_job
            seat1_publish_count = 0

            def gated_require_job(conn, job_id, publish=False):
                nonlocal seat1_publish_count
                if job_id == seat1_job_id and publish:
                    seat1_publish_count += 1
                    # Call #1 is Phase 1b initial claim; call #2 is retry pre-validation.
                    if seat1_publish_count >= 2:
                        raise RuntimeControlError("runtime_paused", "Paused before retry dispatch")
                return real_require_job(conn, job_id, publish=publish)

            monkeypatch.setattr(exec_context, "require_job", gated_require_job)
            expected_code = "runtime_paused"
        else:
            claim_calls_by_job: dict[str, int] = {}

            def gated_claim(self, operation_id, *, job_id=None):
                claim_calls_by_job[job_id] = claim_calls_by_job.get(job_id, 0) + 1
                # Let Seat 0 succeed its retry claim (#2) so it enters next_batch,
                # then fail Seat 1's retry claim (#2) with budget_exceeded.
                if job_id == seat1_job_id and claim_calls_by_job[job_id] >= 2:
                    raise RuntimeControlError("budget_exceeded", "Budget exhausted on Seat 1 retry claim")
                return real_claim(self, operation_id, job_id=job_id)

            monkeypatch.setattr(OperationService, "claim", gated_claim)
            expected_code = "budget_exceeded"

        recovery_cfg = {
            "recovery_policy": {
                "model_transport": {
                    **deepcopy(model_recovery.DEFAULT_MODEL),
                    "backoff_seconds": [0, 0],
                    "jitter_fraction": 0,
                }
            }
        }
        with pytest.raises(RuntimeControlError) as exc_info:
            with execution_scope(db, kind="review", budget_microusd=200_000, config=recovery_cfg) as execution:
                exec_id = execution["execution_id"]
                run_bundle(db, bundle_id, reviewers)

        assert exc_info.value.code == expected_code
        # Only the initial 3 sends (Phase 2 batch 1) occurred; Seat 0 was NEVER dispatched on retry.
        assert len(sent_calls) == 3

        with sqlite3.connect(str(registry_path)) as sc_conn:
            sc_conn.row_factory = sqlite3.Row
            tickets = [dict(r) for r in sc_conn.execute("SELECT operation_id, attempt_number, phase, release_reason FROM sc_tickets")]
        assert tickets and all(t["phase"] == "released" for t in tickets)

        if halt_stage == "pre_validate_require_job":
            assert all(t["release_reason"] == "confirmed_not_sent" for t in tickets)
            # Pre-validation halted before Seat 0 could even claim attempt #2.
            ops = OperationService(db.conn)
            for row in db.fetchall("SELECT operation_id FROM execution_operations"):
                assert len(ops.get(row["operation_id"])["attempts"]) == 1
        else:
            # Seat 0 claimed attempt #2, was NEVER dispatched over HTTP, and was cleanly settled as not_sent (0 hold).
            seat0_call = db.fetchone("SELECT o.operation_id AS call_id, j.action_scope_id FROM execution_operations o JOIN jobs j USING(job_id) WHERE o.job_id=?", (seat0_job_id,))
            assert seat0_call is not None
            seat0_tickets = [t for t in tickets if t["operation_id"] == seat0_call["call_id"]]
            assert [t["attempt_number"] for t in seat0_tickets] == [1, 2]
            assert all(t["phase"] == "released" and t["release_reason"] == "confirmed_not_sent" for t in seat0_tickets)
            assert any(t["release_reason"] == "local_claim_refused" for t in tickets)
            seat0_op = OperationService(db.conn).get(seat0_call["call_id"])
            assert len(seat0_op["attempts"]) == 2
            assert seat0_op["attempts"][-1]["transport_status"] == "not_sent"
            assert seat0_op["attempts"][-1]["held_microusd"] == 0
            assert len(sent_calls) == 3

            # Restore claim & transport, top up budget, and resume via execution_scope + recover_bundle.
            monkeypatch.setattr(OperationService, "claim", real_claim)

            async def ok_send(prepared, profile):
                sent_calls.append(prepared.request_fingerprint)
                request = json.loads(prepared.body["messages"][-1]["content"])
                output = FakeStageClient(db).response(request)
                return _raw(prepared, content=json.dumps(output), model=profile.model)

            monkeypatch.setattr(providers_live, "send_raw", ok_send)
            runtime = RuntimeService(db.conn)
            for scope_id in ("topic", "run:" + exec_id, seat0_call["action_scope_id"]):
                runtime.grant(scope_id, 50_000, idempotency_key=f"topup-{scope_id}")

            with execution_scope(db, kind="review", execution_id=exec_id, config=recovery_cfg):
                # RuntimeService.reconcile() inside execution_scope must NOT brick Seat 0 as outcome_unknown.
                retry_info = OperationService(db.conn).retry_state(seat0_call["call_id"])
                assert retry_info["status"] == "retry_ready"
                assert retry_info["held_microusd"] == 0
                assert retry_info["last_failure"]["code"] == "not_sent"
                assert retry_info["last_failure"]["retryable"] is True
                recovered = recover_bundle(db, bundle_id, reviewers=reviewers, retry_not_sent=True)

            assert recovered["status"] == "pass"
            assert evaluate_bundle(db.conn, bundle_id)["status"] == "pass"
            assert len(sent_calls) == 6
    finally:
        db.close()


def test_run_bundle_phase1b_early_control_error_aborts_claimed_seat0_and_recovers(tmp_path, monkeypatch):
    """Regression (Iter 3): Phase 1b early_control_error after Seat 0 claims aborts Seat 0 as not_sent without HTTP dispatch."""
    from copy import deepcopy
    import sqlite3

    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution import shared_capacity
    from edara.framework.providers import resilience as model_recovery
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeService
    from edara.framework.research.reviews import recover_bundle

    db = Database(tmp_path / "phase1b-early-control.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-phase1b-halt-fixture")
    sent_calls: list[str] = []

    async def ok_send(prepared, profile):
        sent_calls.append(prepared.request_fingerprint)
        request = json.loads(prepared.body["messages"][-1]["content"])
        output = FakeStageClient(db).response(request)
        return _raw(prepared, content=json.dumps(output), model=profile.model)

    monkeypatch.setattr(providers_live, "send_raw", ok_send)

    try:
        reviewers = _live_suite(db)
        registry_path = (tmp_path / "registry-phase1b.db").resolve()
        queue = shared_capacity.SharedCapacity(registry_path)
        queue.register({
            "accounts": [{
                "account_id": reviewers[0].client.profile.account_id,
                "base_url": reviewers[0].client.profile.base_url,
                "credential_env": reviewers[0].client.profile.credential_env,
                "capacity": 6,
            }],
            "resources": [],
        })
        gate_binding = {"batch_id": "test-batch-p1b", "entry_id": "entry-0", "registry_path": str(registry_path)}
        gate_alias = "account:" + reviewers[0].client.profile.account_id
        monkeypatch.setattr(shared_capacity, "model_gate", lambda conn, job_id, profile: (queue, gate_binding, [gate_alias]))

        _, packet, binding, policy = _inputs(db, stage="proposal", reviewers=reviewers)
        # Quote per seat is ~7,919 microUSD: 10,000 allows Seat 0 claim() and triggers real budget_exceeded on Seat 1 claim().
        policy.update(mode="live", budget_microusd=10_000, policy_version=LIGHT_POLICY, author_model_family="author-fixture")
        binding["policy_version"] = LIGHT_POLICY
        bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

        seat0_job_id = "job-rra-" + __import__("hashlib").sha256(
            json.dumps([bundle_id, "reviewer", reviewers[0].reviewer_id], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]

        recovery_cfg = {
            "recovery_policy": {
                "model_transport": {
                    **deepcopy(model_recovery.DEFAULT_MODEL),
                    "backoff_seconds": [0, 0],
                    "jitter_fraction": 0,
                }
            }
        }
        with pytest.raises(FrameworkError) as exc_info:
            with execution_scope(db, kind="review", budget_microusd=10_000, config=recovery_cfg) as execution:
                exec_id = execution["execution_id"]
                run_bundle(db, bundle_id, reviewers)

        assert exc_info.value.code == "budget_exceeded"
        # Seat 0 was NEVER sent over HTTP despite succeeding Phase 1b claim before Seat 1 hit budget_exceeded.
        assert sent_calls == []

        seat0_row = db.fetchone(
            "SELECT o.operation_id AS call_id, j.action_scope_id FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id WHERE o.job_id=?",
            (seat0_job_id,),
        )
        assert seat0_row is not None
        seat0_op = OperationService(db.conn).get(seat0_row["call_id"])
        assert len(seat0_op["attempts"]) == 1
        assert seat0_op["attempts"][0]["transport_status"] == "not_sent"
        assert seat0_op["attempts"][0]["held_microusd"] == 0

        with sqlite3.connect(str(registry_path)) as sc_conn:
            sc_conn.row_factory = sqlite3.Row
            tickets = [dict(r) for r in sc_conn.execute("SELECT operation_id, phase, release_reason FROM sc_tickets")]
        assert len(tickets) == 2
        assert all(t["phase"] == "released" for t in tickets)
        seat0_tickets = [t for t in tickets if t["operation_id"] == seat0_row["call_id"]]
        assert len(seat0_tickets) == 1 and seat0_tickets[0]["release_reason"] == "confirmed_not_sent"
        assert any(t["operation_id"] != seat0_row["call_id"] and t["release_reason"] == "local_claim_refused" for t in tickets)

        runtime = RuntimeService(db.conn)
        for scope_id in ("topic", "run:" + exec_id, seat0_row["action_scope_id"]):
            runtime.grant(scope_id, 100_000, idempotency_key=f"p1b-topup-{scope_id}")

        with execution_scope(db, kind="review", execution_id=exec_id, config=recovery_cfg):
            retry_info = OperationService(db.conn).retry_state(seat0_row["call_id"])
            assert retry_info["status"] == "retry_ready"
            assert retry_info["held_microusd"] == 0
            assert retry_info["last_failure"]["code"] == "not_sent"
            assert retry_info["last_failure"]["retryable"] is True
            recovered = recover_bundle(db, bundle_id, reviewers=reviewers, retry_not_sent=True)

        assert recovered["status"] == "pass"
        assert evaluate_bundle(db.conn, bundle_id)["status"] == "pass"
        assert len(sent_calls) == 3
    finally:
        db.close()


def test_metadata_client_afetch_throttles_when_opener_is_provided(monkeypatch):
    """Regression (Minor #5): _MetadataClient._afetch applies _athrottle_source even when opener is supplied."""
    import io
    from edara.framework.scout import sources as scout_sources

    monkeypatch.setattr(scout_sources, "_SOURCE_NEXT_ALLOWED", {})

    throttle_calls: list[tuple[str, float]] = []
    real_athrottle = scout_sources._athrottle_source

    async def spy_athrottle(source: str, min_interval_seconds: float) -> None:
        throttle_calls.append((source, min_interval_seconds))
        await real_athrottle(source, min_interval_seconds)

    monkeypatch.setattr(scout_sources, "_athrottle_source", spy_athrottle)

    payload = json.dumps({
        "status": "ok",
        "message": {
            "items": [{
                "DOI": "10.1000/opener-throttle",
                "title": ["Opener Throttled Paper"],
                "URL": "https://doi.org/10.1000/opener-throttle",
                "issued": {"date-parts": [[2025]]},
            }]
        },
    }).encode("utf-8")

    class _FakeResponse(io.BytesIO):
        def __init__(self, body: bytes, url: str):
            super().__init__(body)
            self.status = 200
            self.url = url
            self.headers = {}

        def geturl(self):
            return self.url

    seen_urls: list[str] = []

    def fake_opener(req, *, timeout):
        seen_urls.append(req.full_url)
        return _FakeResponse(payload, req.full_url)

    c1 = CrossrefClient(opener=fake_opener, min_interval_seconds=0.15)
    c2 = CrossrefClient(opener=fake_opener, min_interval_seconds=0.15)

    async def run_two():
        t0 = time.monotonic()
        r1, r2 = await asyncio.gather(
            c1.asearch("opener throttle query one"),
            c2.asearch("opener throttle query two"),
        )
        return r1, r2, time.monotonic() - t0

    w1, w2, elapsed = asyncio.run(run_two())
    assert len(w1) == 1 and len(w2) == 1
    assert len(seen_urls) == 2
    assert throttle_calls == [("crossref", 0.15), ("crossref", 0.15)]
    assert elapsed >= 0.14

    # Sequential calls on a single instance also throttle when opener is provided.
    throttle_calls.clear()
    seen_urls.clear()

    async def run_seq():
        t0 = time.monotonic()
        s1 = await c1.asearch("seq one")
        s2 = await c1.asearch("seq two")
        return s1, s2, time.monotonic() - t0

    s1, s2, seq_elapsed = asyncio.run(run_seq())
    assert len(s1) == 1 and len(s2) == 1
    assert len(seen_urls) == 2
    assert throttle_calls == [("crossref", 0.15), ("crossref", 0.15)]
    assert seq_elapsed >= 0.14

    # min_interval_seconds=0 skips throttling even with opener.
    throttle_calls.clear()
    zero_client = CrossrefClient(opener=fake_opener, min_interval_seconds=0)
    w3 = asyncio.run(zero_client.asearch("no throttle query"))
    assert len(w3) == 1
    assert throttle_calls == []

