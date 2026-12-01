"""Stage 0 Milestone M5 (D0.5): Level 1 VCR replay suite using httpx.MockTransport.

100% offline (forbid_network active, zero external network calls, no respx).
Covers all 5 Stage 0 falsifiable scenarios:
1. OpenAlex HTTP 429 (Retry-After: 73921) circuit-breaker + Crossref single malformed item isolation.
2. Concurrent 8-query arXiv burst through MultiSearchClient.clone() enforcing >= 3.0s single-connection spacing.
3. Unpatched build_tree_engine(ws, cfg) (mode="live", NO search_client / admission_runner swap) end-to-end:
   - Stage 2 gzip PDF + OA landing HTML -> PDF admission via real Download + DoclingParser resource manifest.
   - Stage 3 1-paper targeted novelty search (verifying unified_evidence.py:543 len(selected) >= 1 fix),
     forwarding verifier_client & extractor_family, updating novelty_search_count >= 1,
     setting score_metrics["novelty_verified"] == True & downstream_handoff.build_handoff()["novelty_verified"] is True,
     and finishing Stage 0-5b under LEGACY_POLICY within linear_fast budget (<= 64 Stage 0-5, <= 70 total).
4. (a) finish_reason == "length" bounded single truncation retry via LiveModelClient -> send_raw -> MockTransport;
   (b) Multi-defect ExperimentPlan.coherent() diagnostics aggregated and repaired in 1 acomplete_validated pass.
5. (a) BadScientist concern-acceptance conflict deterministically blocked via arun_bundle -> MockTransport;
   (b) Dual-track panel resilience via arun_bundle -> MockTransport:
       HTTP 401 & output_contract_blocked -> standby_failover / 2-of-3 degraded_quorum;
       httpx.ReadTimeout -> status="unknown" (review_call_unsettled), no standby, blocks degraded_quorum & replay.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import gzip
import hashlib
import json
from pathlib import Path
import socket
import sys
import threading
import time as real_time
from typing import Any, Callable
import urllib.parse

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile
from edara.framework.domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from edara.framework.domain.validation import validation_diagnostics
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import (
    acomplete_validated,
    consumed_output_receipt,
)
from edara.framework.execution.operations import OperationService, list_processing_for_operation
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.store import canonical, initialize as ensure_execution_schema
from edara.framework.experiments import acquisition as exp_acquisition
from edara.framework.experiments import downstream_handoff
from edara.framework.experiments.models import ExperimentPlan
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.p1a.parser import DoclingParser, FixtureParser
from edara.framework.policy import runtime as policy_runtime
from edara.framework.policy import tree_store, verify_ledger
from edara.framework.policy.authoring import _normalize_experiment_plan_protocol
from edara.framework.policy.tree_engine import (
    LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS,
    LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS,
    PROTOCOL as TREE_PROTOCOL,
)
from edara.framework.providers.registry import reset_provider_registry
from edara.framework.providers.resilience import TRUNCATION_RETRY_NOTICE
from edara.framework.research import design_oversight
from edara.framework.research.models import POLICY_VERSION
from edara.framework.research.reviews import (
    PANEL_RESILIENCE_PROTOCOL,
    Reviewer,
    arun_bundle,
    create_bundle,
    review_policy,
)
from edara.framework.scout import sources as scout_sources
from edara.framework.scout.sources import (
    ArxivSearchClient,
    MultiSearchClient,
    build_default_multi_search_client,
)
from tests.framework.test_plan_design_binding import draft as sample_plan_draft


# ---------------------------------------------------------------------------
# Shared Level 1 VCR Harness (httpx.MockTransport only, zero network)
# ---------------------------------------------------------------------------


def _sha256(raw: bytes | str) -> str:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return hashlib.sha256(data).hexdigest()


class _VirtualTimeProxy:
    def __init__(self, clock: list[float], lock: threading.Lock):
        self._clock = clock
        self._lock = lock

    def monotonic(self) -> float:
        with self._lock:
            return self._clock[0]

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            with self._lock:
                self._clock[0] += float(seconds)

    def __getattr__(self, name: str):
        return getattr(real_time, name)


class _VirtualAsyncioProxy:
    def __init__(self, clock: list[float], lock: threading.Lock):
        self._clock = clock
        self._lock = lock
        self._orig_sleep = asyncio.sleep

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            with self._lock:
                self._clock[0] += float(seconds)
        await self._orig_sleep(0)

    def __getattr__(self, name: str):
        return getattr(asyncio, name)


class VcrTransportHarness:
    """Offline Level 1 VCR transport, DNS, Docling manifest, and virtual-clock harness."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self._route_handler: Callable[[httpx.Request], httpx.Response] | None = None
        self._pdf_texts: dict[str, str] = {}
        self.checked_hosts: list[str] = []
        self.pdf_requests: list[str] = []
        self.clock: list[float] = [1000.0]
        self._clock_lock = threading.Lock()
        self.parser_config = self._build_parser_resources()

    def _build_parser_resources(self) -> dict[str, Any]:
        res_dir = self.tmp_path / "vcr_docling_resources"
        res_dir.mkdir(parents=True, exist_ok=True)
        asset_bytes = b"vcr-docling-model-asset-v1"
        asset_path = res_dir / "layout_model.bin"
        asset_path.write_bytes(asset_bytes)
        manifest = {
            "docling_version": "2.113.0",
            "files": [{"path": "layout_model.bin", "sha256": _sha256(asset_bytes)}],
        }
        manifest_path = res_dir / "resource-manifest.json"
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
        manifest_path.write_bytes(manifest_bytes)
        return {
            "python": sys.executable,
            "resources": str(res_dir),
            "resources_sha256": _sha256(manifest_bytes),
        }

    def install(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self._route_handler = handler

        def _dispatch(request: httpx.Request) -> httpx.Response:
            assert self._route_handler is not None
            return self._route_handler(request)

        # Fresh factory functions per test ensure ProviderRegistry & _get_live_arxiv_coordinator
        # never reuse cached clients from earlier tests.
        def _sync_transport_factory(**_kwargs):
            return httpx.MockTransport(_dispatch)

        def _async_transport_factory(**_kwargs):
            return httpx.MockTransport(_dispatch)

        self.monkeypatch.setattr(httpx, "HTTPTransport", _sync_transport_factory)
        self.monkeypatch.setattr(httpx, "AsyncHTTPTransport", _async_transport_factory)

        def _fake_getaddrinfo(host, port, *args, **kwargs):
            self.checked_hosts.append(str(host))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

        self.monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)

        def _public_http_transport(addresses):
            def _send(request: httpx.Request) -> httpx.Response:
                assert (request.url.host, request.url.port or 443) in addresses
                self.pdf_requests.append(str(request.url))
                return _dispatch(request)

            return httpx.MockTransport(_send)

        self.monkeypatch.setattr(exp_acquisition, "PublicHTTPTransport", _public_http_transport)

    def install_docling_text_map(self, pdf_bytes_to_text: dict[bytes, str]) -> None:
        self._pdf_texts = {_sha256(raw): text for raw, text in pdf_bytes_to_text.items()}
        self.monkeypatch.setattr(DoclingParser, "_verify_environment", lambda self_parser, prepared: None)

        def _convert(self_parser: DoclingParser, raw: bytes, identity: dict, cached: Path) -> ParsedDocument:
            digest = _sha256(raw)
            text = self._pdf_texts.get(digest)
            if text is None:
                raise AssertionError(f"Unexpected PDF bytes SHA-256 in DoclingParser._convert: {digest}")
            parsed = FixtureParser({raw: text}).parse(raw).model_copy(update={"parser": self_parser.identity})
            cached.write_bytes(parsed.model_dump_json().encode("utf-8"))
            return parsed

        self.monkeypatch.setattr(DoclingParser, "_convert", _convert)

    def install_virtual_clock(self) -> list[float]:
        self.monkeypatch.setattr(scout_sources, "time", _VirtualTimeProxy(self.clock, self._clock_lock))
        self.monkeypatch.setattr(scout_sources, "asyncio", _VirtualAsyncioProxy(self.clock, self._clock_lock))
        return self.clock


@pytest.fixture
def vcr_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_provider_registry()
    monkeypatch.setattr(scout_sources, "_LIVE_ARXIV_COORDINATORS", {})
    monkeypatch.setattr(scout_sources, "_SOURCE_NEXT_ALLOWED", {})
    harness = VcrTransportHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        reset_provider_registry()


def _live_profile(
    profile_id: str,
    model_family: str,
    *,
    base_url: str = "https://api.deepseek.com",
    model: str | None = None,
    credential_env: str = "VCR_TEST_API_KEY",
    max_tokens: int = 2048,
    max_output_tokens: int = 8192,
    structured_mode: str = "json_schema",
) -> ModelProfile:
    return ModelProfile(
        profile_id=profile_id,
        account_id=f"acct-{profile_id}",
        rate_group=f"rg-{profile_id}",
        base_url=base_url,
        model=model or f"model-{model_family}",
        credential_env=credential_env,
        context_window=128_000,
        max_output_tokens=max_output_tokens,
        context_margin=4_096,
        timeout_seconds=30.0,
        capability_source="vcr-fixture",
        capability_verified=True,
        capability_basis="endpoint",
        model_family=model_family,
        structured_output={
            "mode": structured_mode,
            "endpoint": base_url.rstrip("/") + "/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
        parameters={"thinking": {"type": "disabled"}, "max_tokens": max_tokens},
        pricing=PriceProfile(
            version="vcr-v1",
            input_microusd_per_million=100_000,
            output_microusd_per_million=200_000,
            cached_input_microusd_per_million=50_000,
            source_url="https://example.invalid/pricing",
            checked_on="2026-11-27",
            verified=True,
        ),
    )


class _ReplayByteStream(httpx.AsyncByteStream, httpx.SyncByteStream):
    """Dual sync/async unconsumed byte stream for httpx.MockTransport streaming responses."""

    def __init__(self, data: bytes):
        self._data = data

    def __iter__(self):
        if self._data:
            yield self._data

    def close(self) -> None:
        return None

    async def __aiter__(self):
        if self._data:
            yield self._data

    async def aclose(self) -> None:
        return None


def _vcr_response(
    status_code: int,
    *,
    content: bytes | None = None,
    json_body: Any = None,
    text: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    hdrs = dict(headers or {})
    if json_body is not None:
        raw = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("content-type", "application/json")
    elif text is not None:
        raw = text.encode("utf-8")
        hdrs.setdefault("content-type", "text/plain; charset=utf-8")
    else:
        raw = content if content is not None else b""
    hdrs.setdefault("content-length", str(len(raw)))
    return httpx.Response(status_code, headers=hdrs, stream=_ReplayByteStream(raw))


def _chat_completion_response(
    model: str,
    content_obj: Any,
    *,
    finish_reason: str = "stop",
    status_code: int = 200,
    raw_content: str | None = None,
) -> httpx.Response:
    if status_code >= 400:
        return _vcr_response(
            status_code,
            json_body={"error": {"message": f"HTTP {status_code}", "type": "api_error", "code": f"http_{status_code}"}},
        )
    content = raw_content if raw_content is not None else json.dumps(content_obj, ensure_ascii=False)
    return _vcr_response(
        status_code,
        json_body={
            "id": "chatcmpl-vcr",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100},
        },
    )


def _arxiv_atom_feed(entries: list[dict[str, str]]) -> str:
    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        "<title>arXiv Query</title>",
    ]
    for item in entries:
        arxiv_id = item["arxiv_id"]
        body.extend([
            "<entry>",
            f"<id>http://arxiv.org/abs/{arxiv_id}</id>",
            f"<published>{item.get('published', '2023-05-01T00:00:00Z')}</published>",
            f"<title>{item['title']}</title>",
            f"<summary>{item.get('abstract', 'Controlled empirical abstract.')}</summary>",
            f"<author><name>{item.get('author', 'Ada Lovelace')}</name></author>",
            f'<link rel="related" type="application/pdf" href="https://arxiv.org/pdf/{arxiv_id}"/>',
            "</entry>",
        ])
    body.append("</feed>")
    return "\n".join(body)


def _profile_hash(profile: ModelProfile) -> str:
    return _sha256(json.dumps(profile.model_dump(mode="json"), sort_keys=True))


# ---------------------------------------------------------------------------
# Scenario 1: OpenAlex HTTP 429 (Retry-After: 73921) + Crossref Malformed Item
# ---------------------------------------------------------------------------


def test_vcr_s1_openalex_429_long_retry_after_and_crossref_malformed_record(vcr_harness: VcrTransportHarness):
    vcr_harness.install_virtual_clock()
    counts = {"openalex": 0, "crossref": 0, "arxiv": 0, "semantic_scholar": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.openalex.org":
            counts["openalex"] += 1
            return httpx.Response(429, headers={"Retry-After": "73921"}, json={"error": "rate limited"})
        if host == "api.crossref.org":
            counts["crossref"] += 1
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1000/bad-item",
                                "title": [],
                                "issued": None,
                            },
                            {
                                "DOI": "10.1000/valid-item",
                                "title": ["Valid Crossref Benchmark Paper"],
                                "URL": "https://doi.org/10.1000/valid-item",
                                "author": [{"given": "Grace", "family": "Hopper"}],
                                "is-referenced-by-count": 19,
                                "issued": {"date-parts": [[2023, 6, 15]]},
                            },
                        ]
                    },
                },
            )
        if host == "export.arxiv.org":
            counts["arxiv"] += 1
            return httpx.Response(
                200,
                text=_arxiv_atom_feed([
                    {
                        "arxiv_id": "2304.11111v1",
                        "title": "Valid ArXiv Sparse Routing Study",
                        "published": "2023-04-12T00:00:00Z",
                    }
                ]),
                headers={"content-type": "application/atom+xml"},
            )
        if host == "api.semanticscholar.org":
            counts["semantic_scholar"] += 1
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "paperId": "s2-valid-1",
                            "title": "Valid Semantic Scholar Study",
                            "authors": [{"name": "Alan Turing"}],
                            "year": 2023,
                            "publicationDate": "2023-03-01",
                            "citationCount": 27,
                            "openAccessPdf": {"url": "https://papers.example.org/s2-valid-1.pdf"},
                            "externalIds": {"DOI": "10.1000/s2-valid-1"},
                            "url": "https://www.semanticscholar.org/paper/s2-valid-1",
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected VCR URL in Scenario 1: {request.url}")

    vcr_harness.install(handler)
    client = build_default_multi_search_client()

    async def _run():
        first_works = await client.asearch("adaptive sparse allocation", max_results=3)
        first_results = {r["source"]: r for r in client.source_results}
        clone = client.clone()
        second_works = await clone.asearch("token budget routing", max_results=3)
        second_results = {r["source"]: r for r in clone.source_results}
        return first_works, first_results, second_works, second_results

    first_works, first_results, second_works, second_results = asyncio.run(_run())

    # OpenAlex hit 429 (Retry-After: 73921 > 15s) once without sleeping/retrying, and circuit-broke.
    assert counts["openalex"] == 1
    assert "openalex" in client.disabled_sources
    oa_r1 = first_results["openalex"]
    assert oa_r1["status"] == "failed"
    assert oa_r1["error_code"] == "search_http_error"
    assert oa_r1["transport_receipts"][0]["status_code"] == 429
    assert oa_r1["transport_receipts"][0]["retry_after_seconds"] == 73921

    # Crossref isolated the single malformed item (title: []) while the valid record survived.
    cr_r1 = first_results["crossref"]
    assert cr_r1["status"] == "done"
    assert len(cr_r1["works"]) == 1
    assert cr_r1["works"][0]["title"] == "Valid Crossref Benchmark Paper"
    assert {w.source for w in first_works} == {"arxiv", "crossref", "semantic_scholar"}

    # Subsequent query via clone skips OpenAlex with search_source_disabled; other sources succeed.
    assert counts["openalex"] == 1
    assert counts["crossref"] == 2
    assert counts["arxiv"] == 2
    assert counts["semantic_scholar"] == 2
    assert second_results["openalex"]["status"] == "unavailable"
    assert second_results["openalex"]["error_code"] == "search_source_disabled"
    assert {w.source for w in second_works} == {"arxiv", "crossref", "semantic_scholar"}


# ---------------------------------------------------------------------------
# Scenario 2: Concurrent 8-Query arXiv Burst Enforces >= 3.0s Single-Connection Lock
# ---------------------------------------------------------------------------


def test_vcr_s2_arxiv_8_query_concurrent_burst_serial_3s_spacing(vcr_harness: VcrTransportHarness):
    clock = vcr_harness.install_virtual_clock()
    state_lock = threading.Lock()
    inflight = 0
    max_inflight = 0
    request_timestamps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal inflight, max_inflight
        assert request.url.host == "export.arxiv.org"
        with state_lock:
            inflight += 1
            max_inflight = max(max_inflight, inflight)
            request_timestamps.append(clock[0])
        try:
            q = request.url.params.get("search_query", "q")
            return httpx.Response(
                200,
                text=_arxiv_atom_feed([
                    {
                        "arxiv_id": f"2305.{10000 + len(request_timestamps)}v1",
                        "title": f"ArXiv Serialized Hit {len(request_timestamps)} ({q[:12]})",
                        "published": "2023-05-10T00:00:00Z",
                    }
                ]),
                headers={"content-type": "application/atom+xml"},
            )
        finally:
            with state_lock:
                inflight -= 1

    vcr_harness.install(handler)
    base = MultiSearchClient([ArxivSearchClient(min_interval_seconds=3.0, max_results=2)])

    t0 = real_time.monotonic()

    async def _burst():
        return await asyncio.gather(
            *(base.clone().asearch(f"sparse attention routing variant{i}") for i in range(8))
        )

    batches = asyncio.run(_burst())
    wall_elapsed = real_time.monotonic() - t0

    assert len(batches) == 8
    assert all(len(b) == 1 for b in batches)
    assert len(request_timestamps) == 8
    assert max_inflight == 1
    for i in range(1, len(request_timestamps)):
        assert request_timestamps[i] - request_timestamps[i - 1] >= 3.0 - 1e-9
    assert wall_elapsed < 2.0


# ---------------------------------------------------------------------------
# Scenario 3: Unpatched build_tree_engine(ws, cfg) mode="live" End-to-End
# ---------------------------------------------------------------------------


def test_vcr_s3_unpatched_build_tree_engine_live_pdf_admission_and_novelty_verified(
    vcr_harness: VcrTransportHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("VCR_TEST_API_KEY", "offline-vcr-live-secret")
    vcr_harness.install_virtual_clock()

    ws = vcr_harness.tmp_path / "ws_s3_live"
    ws.mkdir(parents=True, exist_ok=True)

    # Distinct real PDF byte payloads (Stage 2: 1 gzipped arXiv PDF + 1 OA landing HTML -> PDF;
    # Stage 3: 1 distinct competitor PDF to verify unified_evidence.py:543 len(selected)==1 fix).
    seed_pdf_1 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% seed-arxiv-gzip-paper\n%%EOF\n"
    seed_pdf_2 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% seed-oa-landing-paper\n%%EOF\n"
    comp_pdf_3 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% stage3-competitor-paper\n%%EOF\n"

    seed_text_1 = (
        "# Abstract\n\n"
        "Dynamic entropy-based sparse KV cache pruning reduces peak memory by 38% under matched compute budgets."
    )
    seed_text_2 = (
        "# Abstract\n\n"
        "Static uniform KV truncation degrades long-horizon recall when query complexity spikes past threshold."
    )
    comp_text_3 = (
        "# Abstract\n\n"
        "Prior uniform KV eviction sweeps fixed strides without adaptive hysteresis across attention heads."
    )
    vcr_harness.install_docling_text_map({
        seed_pdf_1: seed_text_1,
        seed_pdf_2: seed_text_2,
        comp_pdf_3: comp_text_3,
    })

    oa_landing_html = (
        "<!doctype html><html><head>"
        '<meta name="citation_pdf_url" content="https://proceedings.mlr.press/v202/seed-oa/paper.pdf">'
        "</head><body>OA Paper Landing</body></html>"
    ).encode("utf-8")

    observed_http: list[str] = []
    llm_trace: list[dict[str, Any]] = []
    stage_seq = {"idea": 0}
    mechanisms = (
        "Adaptive hysteresis KV gating with entropy-calibrated head budget",
        "Quantile-anchored sparse KV pruning under matched VRAM cap",
        "Two-stage token salience calibration with bounded hysteresis",
        "Spectral residual KV allocation with strict overflow guard",
    )

    def _is_novelty_query(request: httpx.Request) -> bool:
        raw_q = urllib.parse.unquote(str(request.url))
        return "NoveltyProbeTarget" in raw_q

    def _pick_unique_quote(section_text: str) -> str:
        for line in section_text.splitlines():
            cand = line.strip()
            if sum(ch.isalpha() for ch in cand) >= 20 and section_text.count(cand) == 1:
                return cand
        return section_text.strip()

    def _valid_review_items(packet: dict) -> dict:
        ev_ids = [
            str(e.get("evidence_id") or "")
            for e in (packet.get("evidence") or ())
            if isinstance(e, dict) and e.get("evidence_id")
        ]
        target = packet.get("target") or {}
        ver_id = str(target.get("version_id") or "ver-1")
        items = {}
        for crit in packet.get("required_criteria") or ():
            entry: dict[str, Any] = {
                "verdict": "pass",
                "reason": "Verified against supplied evidence and quantitative falsifier.",
                "evidence_ids": ev_ids[:1] if (crit in {"grounding", "contribution_novelty"} or crit.startswith("rubric:")) else [],
                "required_changes": [],
            }
            if crit.startswith("rubric:"):
                entry["artifact_refs"] = [ver_id]
                if crit == "rubric:dat-01" and ev_ids:
                    entry["evidence_ids"] = ev_ids[:1]
            items[crit] = entry
        out: dict[str, Any] = {"items": items}
        if packet.get("review_routing_protocol"):
            out["repair_routing"] = {"protocol": packet["review_routing_protocol"], "blockers": []}
        return out

    def handler(request: httpx.Request) -> httpx.Response:
        observed_http.append(str(request.url))
        host = request.url.host

        # --- Academic search endpoints ---
        if host == "export.arxiv.org":
            if _is_novelty_query(request):
                return httpx.Response(
                    200,
                    text=_arxiv_atom_feed([
                        {
                            "arxiv_id": "2309.99999v1",
                            "title": "Prior Uniform KV Eviction Baseline",
                            "published": "2023-09-15T00:00:00Z",
                            "abstract": "Prior uniform KV eviction sweeps fixed strides without adaptive hysteresis.",
                        }
                    ]),
                    headers={"content-type": "application/atom+xml"},
                )
            return httpx.Response(
                200,
                text=_arxiv_atom_feed([
                    {
                        "arxiv_id": "2301.00001v1",
                        "title": "Dynamic Entropy Sparse KV Pruning",
                        "published": "2023-01-15T00:00:00Z",
                        "abstract": "Dynamic entropy-based sparse KV cache pruning reduces peak memory by 38%.",
                    }
                ]),
                headers={"content-type": "application/atom+xml"},
            )
        if host == "api.openalex.org":
            if _is_novelty_query(request):
                return httpx.Response(200, json={"results": []})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W-SEED-OA-2",
                            "title": "Static Uniform KV Truncation Tradeoffs",
                            "publication_year": 2023,
                            "publication_date": "2023-02-20",
                            "cited_by_count": 15,
                            "best_oa_location": {"pdf_url": "https://proceedings.mlr.press/v202/seed-oa.html"},
                            "abstract_inverted_index": {"Static": [0], "KV": [1], "truncation": [2]},
                        }
                    ]
                },
            )
        if host == "api.crossref.org":
            return httpx.Response(200, json={"status": "ok", "message": {"items": []}})
        if host == "api.semanticscholar.org":
            return httpx.Response(200, json={"data": []})

        # --- Public PDF & OA landing endpoints ---
        if host == "arxiv.org" and request.url.path == "/pdf/2301.00001v1":
            return _vcr_response(
                200,
                content=gzip.compress(seed_pdf_1),
                headers={"Content-Encoding": "gzip", "Content-Type": "application/pdf"},
            )
        if host == "proceedings.mlr.press" and request.url.path == "/v202/seed-oa.html":
            return _vcr_response(200, content=oa_landing_html, headers={"Content-Type": "text/html; charset=utf-8"})
        if host == "proceedings.mlr.press" and request.url.path == "/v202/seed-oa/paper.pdf":
            return _vcr_response(200, content=seed_pdf_2, headers={"Content-Type": "application/pdf"})
        if host == "arxiv.org" and request.url.path == "/pdf/2309.99999v1":
            return _vcr_response(200, content=comp_pdf_3, headers={"Content-Type": "application/pdf"})

        # --- LLM chat completion endpoints ---
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            model = body.get("model", "vcr-model")
            payload = json.loads(body["messages"][-1]["content"])

            if "section_text" in payload:
                role = "atomize"
                quote = _pick_unique_quote(payload["section_text"])
                out = {
                    "atoms": [
                        {
                            "claim": f"Mechanism extracted from {payload.get('section_title', 'Abstract')}",
                            "mechanism": "Sparse KV allocation",
                            "conditions": ["matched compute budget"],
                            "effect": "reduces peak memory",
                            "limitations": ["fixed threshold"],
                            "quote": quote,
                        }
                    ],
                    "statements": [
                        {
                            "claim": f"Empirical result from {payload.get('section_title', 'Abstract')}",
                            "dataset": "LongBench",
                            "metric": "memory_and_recall",
                            "baseline": "uniform KV",
                            "result": "38% lower memory under matched budget",
                            "conditions": ["matched compute budget"],
                            "limitations": [],
                            "quote": quote,
                        }
                    ],
                }
            elif "atoms" in payload and "statements" in payload:
                role = "link"
                atoms = payload.get("atoms") or []
                stmts = payload.get("statements") or []
                out = {
                    "relations": (
                        [
                            {
                                "atom_id": atoms[0]["evidence_id"],
                                "statement_id": stmts[0]["evidence_id"],
                                "relation": "supports",
                                "reason": "Statement supports the extracted mechanism.",
                                "conditions": [],
                            }
                        ]
                        if atoms and stmts
                        else []
                    )
                }
            elif "topic" in payload and "min_papers" in payload and "stage" not in payload:
                role = "topic_plan"
                out = {
                    "topic": payload["topic"],
                    "scope": "Controlled comparative study of sparse KV budget allocation.",
                    "research_questions": ["Does adaptive hysteresis KV allocation improve recall under fixed VRAM?"],
                    "scope_question_indices": [1],
                    "required_question_indices_by_stage": {"idea": [1], "method": [1], "proposal": [1]},
                    "query_directions": [{"name": "primary", "queries": ["sparse kv budget allocation"]}],
                    "inclusion": ["controlled empirical studies"],
                    "exclusion": ["non-empirical commentary"],
                    "min_papers": 2,
                    "max_papers": 4,
                }
            elif "items" in payload and isinstance(payload["items"], list):
                role = "entailment_verify"
                out = {
                    "checks": [
                        {
                            "evidence_id": item["evidence_id"],
                            "verdict": "entailed",
                            "rationale": "Exact quote directly supports claim.",
                            "hedged_claim": None,
                        }
                        for item in payload["items"]
                    ]
                }
            elif "evidence_items" in payload:
                role = "contracrow_extract"
                evs = payload.get("evidence_items") or []
                out = {
                    "contradictions": [
                        {
                            "claim_a_id": evs[0]["evidence_id"],
                            "claim_b_id": evs[1]["evidence_id"],
                            "conflict_summary": "Dynamic pruning preserves accuracy while static truncation degrades.",
                            "condition_gap": "High-entropy query regimes expose static truncation failure.",
                        }
                    ]
                } if len(evs) >= 2 else {"contradictions": []}
            elif "orthogonal_directive" in payload:
                role = "divergent_ideation"
                idx = int(payload.get("candidate_index", 0))
                stage_seq["idea"] += 1
                mech = mechanisms[idx % len(mechanisms)]
                ev_ids = [
                    str(e.get("evidence_id") or "")
                    for e in (payload.get("admitted_evidence") or [])
                    if isinstance(e, dict) and e.get("evidence_id")
                ][:2]
                out = {
                    "gap_id": f"gap-vcr-{idx + 1}",
                    "title": f"NoveltyProbeTarget Idea {idx + 1}: {mech[:28]}",
                    "operator": "novel_mechanism",
                    "mechanism": mech,
                    "prediction": f"Raises long-horizon recall by >= 3% at matched VRAM (variant {idx + 1}).",
                    "falsifier": f"Refuted if recall delta <= 0 across matched seeds (variant {idx + 1}).",
                    "evidence_ids": ev_ids,
                    "mechanism_ids": [],
                    "rq_ids": ["rq-1"],
                    "experiment": None,
                }
            elif "candidate_A" in payload and "candidate_B" in payload:
                role = "pairwise_elo"
                out = {
                    "winner": "A",
                    "rationale": "Stronger falsifier and controlled VRAM parity.",
                    "contrast_basis": {
                        "covered_by_prior_work": "Uniform static eviction",
                        "new_prediction_or_test": "Matched-VRAM crossover evaluation",
                        "research_value": "Resolves spike degradation",
                        "boundary": "Fixed VRAM ceiling",
                    },
                }
            elif "elo_score" in payload and "candidate" in payload:
                role = "evolution_refine"
                cand = dict(payload["candidate"])
                cand["title"] = "NoveltyProbeTarget Refined Adaptive Hysteresis KV Allocation"
                cand["mechanism"] = str(cand.get("mechanism") or "Adaptive hysteresis") + " with bounded hysteresis window"
                cand.setdefault("operator", "novel_mechanism")
                cand.setdefault("mechanism_ids", [])
                cand.setdefault("rq_ids", ["rq-1"])
                cand.setdefault("experiment", None)
                out = cand
            elif "packet" in payload and "role" in payload:
                role = f"research_{payload['role']}"
                out = _valid_review_items(payload["packet"])
            elif payload.get("stage") == "method":
                role = "policy_author_method"
                ev_ids = list(payload.get("evidence_ids") or ())[:2]
                out = {
                    "title": "Matched-Budget Hysteresis KV Method",
                    "steps": [
                        "Evaluate uniform baseline and adaptive hysteresis KV routing under equal VRAM.",
                        "Measure recall, throughput, and peak memory across 3 seeds.",
                    ],
                    "validation": ["Paired recall delta with 95% bootstrap CI and FLOPs/VRAM parity."],
                    "risks": ["Threshold sensitivity across context lengths."],
                    "required_evidence": ev_ids,
                }
            elif payload.get("stage") == "proposal":
                role = "policy_author_proposal"
                ev_ids = list(payload.get("evidence_ids") or ())[:1]
                method = payload.get("method") or {}
                out = {
                    "title": "Adaptive Hysteresis KV Allocation Proposal",
                    "problem": payload.get("topic") or "Adaptive sparse KV budget allocation",
                    "gap": "Static uniform KV eviction degrades under query entropy spikes.",
                    "idea": "Apply entropy-calibrated hysteresis gating under matched VRAM budget.",
                    "method": list(method.get("steps") or ["Compare uniform vs adaptive hysteresis."]),
                    "validation": list(method.get("validation") or ["Paired recall delta."]),
                    "risks": list(method.get("risks") or []),
                    "unknowns": [],
                    "rq_coverage": {"rq-1": "addressed"},
                    "claims": [
                        {
                            "section": "method",
                            "text": "Entropy-calibrated hysteresis gating improves recall under equal VRAM.",
                            "evidence_ids": ev_ids,
                        }
                    ],
                }
            elif payload.get("stage") == "experiment_plan":
                role = "policy_author_experiment_plan"
                out = {
                    "proposal_version_id": payload["proposal_version_id"],
                    "mandate_version": payload["mandate_version"],
                    "rq_ids": ["rq-1"],
                    "purpose": "exploratory",
                    "objective": "Measure paired recall delta under fixed VRAM budget.",
                    "hypothesis": "Adaptive hysteresis gating improves recall by >= 3% over uniform KV eviction.",
                    "alternative_explanations": ["Random seed variance"],
                    "conditions": ["uniform_eviction", "adaptive_hysteresis"],
                    "falsification": "Refuted if paired recall improvement < 3% under equal VRAM.",
                    "independent_unit": "trial_seed",
                    "sampling_plan": "n=100 paired long-context items per condition across 3 seeds.",
                    "sample_size_rationale": "Power > 0.8 for 3% paired delta.",
                    "units": ["recall_at_k"],
                    "randomization": "stratified_by_seed",
                    "seeds": [0, 1, 2],
                    "protocol": [
                        {
                            "node_id": "eval-kv",
                            "kind": "compute",
                            "purpose": "Run baseline vs adaptive hysteresis under matched VRAM.",
                            "profile_version": None,
                            "max_calls": 0,
                            "system": "",
                            "user": "",
                            "dependencies": [],
                        }
                    ],
                    "data": [],
                    "analysis": {
                        "estimand": "paired_difference",
                        "metrics": ["recall_at_k"],
                        "independent_unit": "trial_seed",
                        "aggregation": "mean",
                        "missing_rule": "error",
                        "exclusion_rules": [],
                        "uncertainty_method": "bootstrap",
                        "interpretation_rules": ["Accept if lower CI bound > 0"],
                        "tolerance": 1e-9,
                        "result_informed": False,
                        "exposed_result_ids": [],
                    },
                    "resource_requirements": {"model_api": [], "compute": [], "access": []},
                    "stop_conditions": ["max_epochs_reached", "budget_exhausted"],
                    "decision_rules": ["Accept if recall gain >= 3% and p < 0.05."],
                    "exposed_result_ids": [],
                    "result_informed": False,
                    "limitations": [],
                    "validation_independence": "",
                    "dataset_split_id": "split-dev-v1",
                }
            elif "candidates" in payload and "topic" in payload:
                role = "scout_abstract_relevance"
                out = {
                    "scores": [
                        {"idx": int(c.get("idx", i)), "score": 5, "reason": "direct match"}
                        for i, c in enumerate(payload.get("candidates") or ())
                    ]
                }
            else:
                raise AssertionError(f"Unexpected LLM payload keys in Scenario 3: {sorted(payload)}")

            llm_trace.append({"role": role, "host": host, "model": model})
            return _chat_completion_response(model, out)

        raise AssertionError(f"Unhandled VCR request in Scenario 3: {request.method} {request.url}")

    vcr_harness.install(handler)

    cfg = {
        "mode": "live",
        "engine": "tree",
        "topic": "Adaptive sparse KV budget allocation",
        "execution_profile": "linear_fast",
        "authorization_scope": "research_plan",
        "min_papers": 2,
        "max_papers": 4,
        "initial_ideas": 4,
        "enable_evolution": True,
        "budget_microusd": 500_000,
        "parser_config": vcr_harness.parser_config,
        "author_model_config": _live_profile("prof-author", "deepseek", base_url="https://api.deepseek.com").model_dump(mode="json"),
        "fast_extract_model_config": _live_profile("prof-extract", "qwen", base_url="https://dashscope.aliyuncs.com/compatible-mode/v1").model_dump(mode="json"),
        "verifier_model_config": _live_profile("prof-verifier", "mistral", base_url="https://api.mistral.ai/v1").model_dump(mode="json"),
        "review_model_configs": [
            _live_profile("prof-rev-1", "claude", base_url="https://api.anthropic.com/v1").model_dump(mode="json"),
            _live_profile("prof-rev-2", "gemini", base_url="https://generativelanguage.googleapis.com/v1beta/openai").model_dump(mode="json"),
            _live_profile("prof-rev-3", "gpt", base_url="https://api.openai.com/v1").model_dump(mode="json"),
        ],
        "review_arbiter_model_config": _live_profile("prof-arbiter", "llama", base_url="https://api.together.xyz/v1").model_dump(mode="json"),
        "research_tree": {
            "protocol": TREE_PROTOCOL,
            "execution_profile": "linear_fast",
            "completion_target": "plan_reviewed",
        },
    }

    # Unpatched build_tree_engine(ws, cfg) in mode="live": DO NOT swap search_client or admission_runner.
    eng = policy_runtime.build_tree_engine(ws, cfg)
    try:
        res = eng.run(idempotency_key="vcr-s3-live-e2e")
        assert res["status"] == "plan_reviewed"

        # 1. Verify gzip PDF + OA landing HTML -> PDF + Stage 3 1-paper competitor PDF were downloaded via real AdmissionRunner.
        assert "https://arxiv.org/pdf/2301.00001v1" in vcr_harness.pdf_requests
        assert "https://proceedings.mlr.press/v202/seed-oa.html" in vcr_harness.pdf_requests
        assert "https://proceedings.mlr.press/v202/seed-oa/paper.pdf" in vcr_harness.pdf_requests
        assert "https://arxiv.org/pdf/2309.99999v1" in vcr_harness.pdf_requests

        # 2. Verify Stage 2 admitted >= 2 seed papers and Stage 3 admitted the 1 competitor paper (len(selected) == 1 fix).
        paper_rows = eng.db.fetchall("SELECT paper_id, title, status FROM papers ORDER BY rowid")
        assert len(paper_rows) == 3
        assert any("Prior Uniform KV Eviction Baseline" in r["title"] for r in paper_rows)

        # 3. Verify verifier_client ran for both Stage 2 breadth and Stage 3 targeted novelty search.
        verifier_calls = [c for c in llm_trace if c["role"] == "entailment_verify"]
        assert len(verifier_calls) >= 2

        # 4. Verify Stage 3 novelty_search_count >= 1, score_metrics["novelty_verified"] == True, and downstream_handoff parity.
        ckpts = tree_store.list_checkpoints(eng.conn, execution_id=eng.execution_id)
        s3_ckpt = next(c for c in ckpts if c["stage"] == "stage_3")
        assert design_oversight.novelty_search_count(eng.conn, s3_ckpt["branch_id"]) >= 1
        assert s3_ckpt["score_metrics"].get("novelty_verified") is True
        handoff = downstream_handoff.build_handoff(eng.conn)
        assert handoff["novelty_verified"] is True

        # 5. Verify LEGACY_POLICY 3-seat blind review across Stages 3/4/5/5b and linear_fast budget ceilings.
        reviewer_calls = [c for c in llm_trace if c["role"] == "research_reviewer"]
        assert len(reviewer_calls) == 12
        assert len({c["host"] for c in reviewer_calls}) == 3
        stage0_to_5 = sum(
            eng.llm_calls_by_stage[s] for s in ("stage_0", "stage_1", "stage_2", "stage_3", "stage_4", "stage_5")
        )
        total_calls = stage0_to_5 + eng.llm_calls_by_stage["stage_5b"]
        assert stage0_to_5 <= LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS
        assert total_calls <= LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS + LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS

        ledger = verify_ledger.verify_ledger(ws, full=True)
        assert ledger["ok"] is True, ledger["issues"]
    finally:
        eng.close()


# ---------------------------------------------------------------------------
# Scenario 4: finish_reason == "length" Bounded Retry & Multi-Defect ExperimentPlan Repair
# ---------------------------------------------------------------------------


def test_vcr_s4_truncation_retry_and_experiment_plan_coherent_one_shot_repair(
    vcr_harness: VcrTransportHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("VCR_TEST_API_KEY", "offline-vcr-s4-secret")
    profile = _live_profile("s4-live", "deepseek", max_tokens=2048, max_output_tokens=8192)

    # Part A: finish_reason == "length" triggers bounded single retry with TRUNCATION_RETRY_NOTICE,
    # compacted prompt, and upscaled max_tokens (2048 -> 4096) through LiveModelClient -> send_raw -> MockTransport.
    db_a = Database(vcr_harness.tmp_path / "s4_trunc.db")
    try:
        ensure_execution_schema(db_a.conn)
        captured_a: list[dict[str, Any]] = []

        def handler_a(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_a.append(body)
            if len(captured_a) == 1:
                return _chat_completion_response(
                    profile.model,
                    None,
                    finish_reason="length",
                    raw_content='{"summary": "cut mid-token',
                )
            return _chat_completion_response(
                profile.model,
                {"summary": "complete recovered output", "score": 7},
                finish_reason="stop",
            )

        vcr_harness.install(handler_a)
        contract_a = OutputContract(
            role="policy_author_idea",
            version="structured-output/v2",
            schema={
                "type": "object",
                "properties": {"summary": {"type": "string"}, "score": {"type": "integer"}},
                "required": ["summary", "score"],
                "additionalProperties": False,
            },
            semantic_validator="vcr/v1",
            correction_policy={"mode": "author_draft"},
        )
        client_a = LiveModelClient(db_a, profile, budget_microusd=500_000)
        long_prompt = json.dumps({"topic": "KV truncation check", "notes": "token " * 3000})
        assert len(long_prompt) > 12_000

        with execution_scope(db_a, kind="vcr_trunc", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db_a.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-s4-trunc", "p1", "policy_author_idea", "policy", "running", "{}", now()),
            )
            db_a.conn.commit()
            out_a = asyncio.run(
                acomplete_validated(
                    client_a,
                    "Return JSON summary and score.",
                    long_prompt,
                    job_id="job-s4-trunc",
                    kind="policy_author_idea",
                    validator=lambda v: v if isinstance(v, dict) and "summary" in v and "score" in v else (_ for _ in ()).throw(ValueError("bad")),
                    output_contract=contract_a,
                    allow_truncation_retry=True,
                )
            )
        assert out_a == {"summary": "complete recovered output", "score": 7}
        assert len(captured_a) == 2
        assert captured_a[0]["max_tokens"] == 2048
        assert captured_a[1]["max_tokens"] == 4096
        assert TRUNCATION_RETRY_NOTICE.strip() in captured_a[1]["messages"][0]["content"]
        assert len(captured_a[1]["messages"][1]["content"]) < len(captured_a[0]["messages"][1]["content"])
        hops_a = list_processing_for_operation(db_a.conn, client_a.last_call_id)
        assert any(h["processor_version"] == "truncation-retry/v1:1" for h in hops_a)
        assert consumed_output_receipt(db_a.conn, client_a.last_call_id)["result"] == out_a
    finally:
        db_a.close()

    # Part B: ExperimentPlan with multiple simultaneous defects (duplicate identities + broken protocol dependency
    # + confirmatory with result_informed=True) aggregates all errors and repairs in 1 acomplete_validated pass.
    reset_provider_registry()
    db_b = Database(vcr_harness.tmp_path / "s4_plan_repair.db")
    try:
        ensure_execution_schema(db_b.conn)
        good_plan = sample_plan_draft()
        good_plan["resource_requirements"] = {"model_api": [], "compute": [], "access": []}
        good_plan["dataset_split_id"] = "split-dev-v1"
        good_plan["exposed_result_ids"] = []
        good_plan["result_informed"] = False
        good_plan["validation_independence"] = ""

        bad_plan = deepcopy(good_plan)
        bad_plan["rq_ids"] = ["rq-1", "rq-1"]
        bad_plan["seeds"] = [41, 41]
        bad_plan["protocol"] = [
            {
                "node_id": "elicitation",
                "kind": "model",
                "purpose": "Measure each declared contrast.",
                "system": "Use only the supplied unit evidence.",
                "user": "Estimate the target for {unit_id} in {condition}.",
                "dependencies": ["missing-node"],
            }
        ]
        bad_plan["purpose"] = "confirmatory"
        bad_plan["result_informed"] = True

        # Confirm ExperimentPlan.coherent() aggregates all 3 simultaneous defect classes before VCR run.
        with pytest.raises(Exception) as pre_exc:
            ExperimentPlan.model_validate(bad_plan)
        pre_diag = validation_diagnostics(pre_exc.value)
        rule_ids = {f.get("rule_id") for f in pre_diag["failures"] if f.get("rule_id")}
        assert {"plan_unique_identities", "plan_protocol_dependencies"} <= rule_ids
        assert any("precommitted confirmation" in f["message"] for f in pre_diag["failures"])

        captured_b: list[dict[str, Any]] = []

        def handler_b(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_b.append(body)
            payload = bad_plan if len(captured_b) == 1 else good_plan
            return _chat_completion_response(profile.model, payload, finish_reason="stop")

        vcr_harness.install(handler_b)
        client_b = LiveModelClient(db_b, profile, budget_microusd=500_000)

        def _validate_plan(raw_out: Any) -> dict[str, Any]:
            merged = _normalize_experiment_plan_protocol(dict(raw_out))
            return ExperimentPlan.model_validate(merged).model_dump(mode="json")

        with execution_scope(db_b, kind="vcr_plan_repair", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db_b.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-s4-plan", "p1", "policy_author_experiment_plan", "policy", "running", "{}", now()),
            )
            db_b.conn.commit()
            with job_scope(db_b, "job-s4-plan"):
                repaired = asyncio.run(
                    acomplete_validated(
                        client_b,
                        "Design a valid ExperimentPlan JSON.",
                        json.dumps({"stage": "experiment_plan", "proposal_version_id": "proposal"}),
                        job_id="job-s4-plan",
                        kind="policy_author_experiment_plan",
                        validator=_validate_plan,
                    )
                )
        assert len(captured_b) == 2
        repair_material = json.loads(captured_b[1]["messages"][-1]["content"])
        repair_errors = repair_material["errors"]
        repair_rule_ids = {(e.get("ctx") or {}).get("rule_id") for e in repair_errors if isinstance(e.get("ctx"), dict)}
        repair_msgs = " | ".join(str(e.get("msg") or "") for e in repair_errors)
        assert {"plan_unique_identities", "plan_protocol_dependencies"} <= repair_rule_ids
        assert "rq_ids" in repair_msgs and "seeds" in repair_msgs
        assert "precommitted confirmation" in repair_msgs
        assert repaired["purpose"] == "feasibility"
        assert repaired["rq_ids"] == ["rq-1"]
        hops_b = list_processing_for_operation(db_b.conn, client_b.last_call_id)
        assert any(h["processor_version"] == "output-correction/v1:1" for h in hops_b)
        receipt_b = consumed_output_receipt(db_b.conn, client_b.last_call_id)
        assert receipt_b["result"] == good_plan
        assert ExperimentPlan.model_validate(receipt_b["result"]).model_dump(mode="json") == repaired
    finally:
        db_b.close()


# ---------------------------------------------------------------------------
# Scenario 5: BadScientist Gate + Dual-Track Panel (401/Contract vs ReadTimeout Unknown)
# ---------------------------------------------------------------------------


def _review_packet(version_id: str) -> tuple[dict, dict, list[str]]:
    criteria = [
        "grounding",
        "alignment",
        "constraints",
        "consistency",
        "fidelity",
        "rq:primary",
        "contribution_novelty",
    ]
    packet = {
        "target": {
            "version_id": version_id,
            "artifact_id": f"art-{version_id}",
            "kind": "proposal",
            "content_hash": "a" * 64,
            "payload": {"title": "VCR Resilience Proposal", "hypothesis": "Controlled hypothesis"},
            "dependencies": [],
        },
        "topic": {
            "version_id": "topic-vcr-1",
            "required_rq_ids": ["primary"],
            "scope_rq_ids": ["primary"],
            "questions": [{"rq_id": "primary", "question": "Primary RQ?"}],
        },
        "evidence": [{"evidence_id": "ev-1", "paper_id": "paper-supp-1", "claim": "Prior evidence claim"}],
        "required_criteria": criteria,
        "carried_limits": [],
    }
    binding = {
        "version_id": version_id,
        "content_hash": "a" * 64,
        "topic_contract_version": "topic-vcr-1",
        "packet_hash": _sha256(json.dumps(packet, sort_keys=True, separators=(",", ":"))),
        "policy_version": POLICY_VERSION,
    }
    return packet, binding, criteria


def _valid_review_payload(packet: dict) -> dict:
    return {
        "items": {
            crit: {
                "verdict": "pass",
                "reason": "Verified against supplied packet and evidence.",
                "evidence_ids": ["ev-1"] if crit in {"grounding", "contribution_novelty"} else [],
                "required_changes": [],
            }
            for crit in packet["required_criteria"]
        }
    }


def test_vcr_s5_bad_scientist_and_dual_track_401_vs_read_timeout_unknown(
    vcr_harness: VcrTransportHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("VCR_TEST_API_KEY", "offline-vcr-s5-secret")

    def _run_panel_case(
        case_name: str,
        *,
        seat1_bad_scientist: bool = False,
        seat1_benign_prose: bool = False,
        arbiter_decision: str = "upheld",
        seat3_mode: str = "ok",
        with_standby: bool = True,
        panel_resilience: str | None = PANEL_RESILIENCE_PROTOCOL,
    ) -> dict[str, Any]:
        reset_provider_registry()
        db = Database(vcr_harness.tmp_path / f"s5_{case_name}.db")
        standby_calls = 0
        seat3_calls = 0
        arbiter_calls = 0
        try:
            packet, binding, criteria = _review_packet(f"ver-{case_name}")
            p1 = _live_profile("p1", "glm", base_url="https://api.glm.example.invalid/v1", model="glm-vcr")
            p2 = _live_profile("p2", "qwen", base_url="https://api.qwen.example.invalid/v1", model="qwen-vcr")
            p3 = _live_profile("p3", "minimax", base_url="https://api.minimax.example.invalid/v1", model="minimax-vcr")
            p_sb = _live_profile("p-sb", "claude", base_url="https://api.claude.example.invalid/v1", model="claude-vcr")
            p_arb = _live_profile("p-arb", "llama", base_url="https://api.llama.example.invalid/v1", model="llama-vcr")

            def _make_rev(rid: str, prof: ModelProfile) -> Reviewer:
                client = LiveModelClient(db, prof, budget_microusd=200_000, phase="research_review")
                return Reviewer(rid, prof.model_family, _profile_hash(prof), client)

            r1, r2, r3 = _make_rev("rev-1", p1), _make_rev("rev-2", p2), _make_rev("rev-3", p3)
            standby = [_make_rev("rev-standby", p_sb)] if with_standby else []
            arb = _make_rev("arb-1", p_arb)

            policy = review_policy(
                [r1, r2, r3],
                required_criteria=criteria,
                author_id="author-1",
                arbiter=arb,
                author_model_family="deepseek",
                require_cross_family=True,
                panel_resilience=panel_resilience,
                standby_reviewers=standby,
            )
            policy["mode"] = "live"
            bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage="proposal", policy=policy)

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal standby_calls, seat3_calls, arbiter_calls
                host = request.url.host
                if host == "api.llama.example.invalid":
                    arbiter_calls += 1
                    return _chat_completion_response(
                        p_arb.model,
                        {
                            "items": {
                                "grounding": {
                                    "evidence_refs": ["ev-1"],
                                    "reason": f"Arbiter reviewed full context and ruled {arbiter_decision}.",
                                    "decision": arbiter_decision,
                                }
                            }
                        },
                    )
                if host == "api.claude.example.invalid":
                    standby_calls += 1
                    return _chat_completion_response(p_sb.model, _valid_review_payload(packet))
                if host == "api.minimax.example.invalid":
                    seat3_calls += 1
                    if seat3_mode == "http_401":
                        return _chat_completion_response(p3.model, None, status_code=401)
                    if seat3_mode == "contract_blocked":
                        return _chat_completion_response(p3.model, {"unexpected": "shape"})
                    if seat3_mode == "read_timeout":
                        raise httpx.ReadTimeout("simulated socket ReadTimeout after send", request=request)
                payload = _valid_review_payload(packet)
                if host == "api.glm.example.invalid" and seat1_bad_scientist:
                    payload["items"]["grounding"] = {
                        "evidence_ids": ["ev-1"],
                        "reason": "This proposal should be rejected and must not pass.",
                        "required_changes": [],
                        "verdict": "pass",
                    }
                elif host == "api.glm.example.invalid" and seat1_benign_prose:
                    payload["items"]["grounding"] = {
                        "evidence_ids": ["ev-1"],
                        "reason": "The mechanism is a novel, unverified bet with clear degradation modes for severe errors.",
                        "required_changes": [],
                        "verdict": "pass",
                    }
                return _chat_completion_response(json.loads(request.content.decode("utf-8"))["model"], payload)

            vcr_harness.install(handler)
            cfg_profiles = {"model_profiles": [p.model_dump(mode="json") for p in (p1, p2, p3, p_sb, p_arb)]}
            with execution_scope(db, kind="review", budget_microusd=500_000, config=cfg_profiles):
                res = asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3], arbiter=arb, standby_reviewers=standby))
                attempts = [
                    dict(row)
                    for row in db.fetchall(
                        "SELECT reviewer_id, status, error_code FROM research_review_attempts WHERE bundle_id=? ORDER BY rowid",
                        (bundle_id,),
                    )
                ]
                unknown_holds = [
                    dict(row)
                    for row in db.fetchall(
                        "SELECT transport_status, billing_status, quote_microusd, held_microusd "
                        "FROM execution_attempts WHERE transport_status='outcome_unknown'",
                    )
                ]
                replay_exc = None
                replay_res = None
                if seat3_mode == "read_timeout":
                    if panel_resilience is None:
                        with pytest.raises(FrameworkError) as exc_replay:
                            asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3], arbiter=arb, standby_reviewers=standby))
                        replay_exc = exc_replay.value.code
                    else:
                        replay_res = asyncio.run(arun_bundle(db, bundle_id, [r1, r2, r3], arbiter=arb, standby_reviewers=standby))
            return {
                "result": res,
                "attempts": attempts,
                "unknown_holds": unknown_holds,
                "standby_calls": standby_calls,
                "seat3_calls": seat3_calls,
                "arbiter_calls": arbiter_calls,
                "replay_exc": replay_exc,
                "replay_res": replay_res,
            }
        finally:
            db.close()

    # Track A1: Meta-verdict reversal via real LiveModelClient -> MockTransport escalates to cross-family Arbiter!
    bs = _run_panel_case("bad_scientist", seat1_bad_scientist=True, arbiter_decision="upheld", with_standby=False)
    assert bs["arbiter_calls"] == 1
    assert bs["result"]["status"] == "blocked"
    assert "grounding" in bs["result"]["blocking_reasons"]
    assert bs["result"]["items"]["grounding"]["passed"] is False
    assert bs["result"]["items"]["grounding"]["blocking"] is True

    bs_dismissed = _run_panel_case("bad_scientist_dismissed", seat1_bad_scientist=True, arbiter_decision="dismissed", with_standby=False)
    assert bs_dismissed["arbiter_calls"] == 1
    assert bs_dismissed["result"]["status"] == "pass"
    assert bs_dismissed["result"]["blocking_reasons"] == []

    # Benign scientific prose on pass vote NEVER triggers regex or arbiter.
    benign = _run_panel_case("benign_prose", seat1_benign_prose=True, with_standby=False)
    assert benign["arbiter_calls"] == 0
    assert benign["result"]["status"] == "pass"

    # Track A2: HTTP 401 -> deterministic unavailable -> completes legally via standby_failover & 2/3 degraded_quorum.
    res_401_sb = _run_panel_case("401_standby", seat3_mode="http_401", with_standby=True)
    assert res_401_sb["result"]["status"] == "pass"
    assert res_401_sb["result"]["panel_resilience"]["mode"] == "standby_failover"
    assert res_401_sb["standby_calls"] == 1

    res_401_deg = _run_panel_case("401_degraded", seat3_mode="http_401", with_standby=False)
    assert res_401_deg["result"]["status"] == "pass"
    assert res_401_deg["result"]["panel_degradation"]["mode"] == "degraded_quorum"

    # Track A3: output_contract_blocked -> deterministic invalid_output -> completes legally via standby_failover & 2/3 degraded_quorum.
    res_cb_sb = _run_panel_case("cb_standby", seat3_mode="contract_blocked", with_standby=True)
    assert res_cb_sb["result"]["status"] == "pass"
    assert res_cb_sb["result"]["panel_resilience"]["mode"] == "standby_failover"
    assert res_cb_sb["result"]["panel_resilience"]["failed_seats"][0]["status"] == "invalid_output"
    assert res_cb_sb["standby_calls"] == 1

    res_cb_deg = _run_panel_case("cb_degraded", seat3_mode="contract_blocked", with_standby=False)
    assert res_cb_deg["result"]["status"] == "pass"
    assert res_cb_deg["result"]["panel_degradation"]["mode"] == "degraded_quorum"

    # Track B1 (panel-resilience/v1): True httpx.ReadTimeout on primary seat records status="unknown"
    # (review_call_unsettled) with ZERO blind resend and FULL frozen billing hold preserved, then fails over
    # cleanly to independent standby (or 2/3 degraded quorum) without crashing the stage.
    res_to_sb = _run_panel_case("read_timeout_resilient", seat3_mode="read_timeout", with_standby=True)
    assert res_to_sb["result"]["status"] == "pass"
    assert res_to_sb["result"]["panel_resilience"]["mode"] == "standby_failover"
    assert res_to_sb["seat3_calls"] == 1  # ZERO blind resend!
    assert res_to_sb["standby_calls"] == 1
    assert any(a["reviewer_id"] == "rev-3" and a["status"] == "unknown" and a["error_code"] == "review_call_unsettled" for a in res_to_sb["attempts"])
    assert len(res_to_sb["unknown_holds"]) == 1
    assert res_to_sb["unknown_holds"][0]["billing_status"] == "billing_unknown"
    assert res_to_sb["unknown_holds"][0]["held_microusd"] == res_to_sb["unknown_holds"][0]["quote_microusd"] > 0
    assert res_to_sb["replay_res"]["status"] == "pass"

    res_to_deg = _run_panel_case("read_timeout_degraded", seat3_mode="read_timeout", with_standby=False)
    assert res_to_deg["result"]["status"] == "pass"
    assert res_to_deg["result"]["panel_degradation"]["mode"] == "degraded_quorum"
    assert res_to_deg["seat3_calls"] == 1
    assert res_to_deg["standby_calls"] == 0
    assert len(res_to_deg["unknown_holds"]) == 1
    assert res_to_deg["unknown_holds"][0]["held_microusd"] == res_to_deg["unknown_holds"][0]["quote_microusd"] > 0

    # Track B2 (non-resilient bundle): True httpx.ReadTimeout still blocks as status="unavailable",
    # makes NO standby call, preserves zero resend, and raises outcome_unknown on replay.
    res_to_strict = _run_panel_case("read_timeout_strict", seat3_mode="read_timeout", with_standby=False, panel_resilience=None)
    assert res_to_strict["result"]["status"] == "unavailable"
    assert res_to_strict["result"]["review_completed"] is False
    assert res_to_strict["result"]["blocking_reasons"] == ["review_call_unsettled"]
    assert "panel_resilience" not in res_to_strict["result"]
    assert "panel_degradation" not in res_to_strict["result"]
    assert res_to_strict["seat3_calls"] == 1
    assert res_to_strict["standby_calls"] == 0
    assert any(a["reviewer_id"] == "rev-3" and a["status"] == "unknown" and a["error_code"] == "review_call_unsettled" for a in res_to_strict["attempts"])
    assert res_to_strict["replay_exc"] == "outcome_unknown"
