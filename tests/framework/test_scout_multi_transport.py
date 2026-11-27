"""Existing JSON sources and partial multi-source proofs with no external HTTP."""
from __future__ import annotations

import hashlib
import io
import json
import urllib.error

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.p1a.db import Database
from edara.framework.scout.runner import ScoutRunner
from edara.framework.scout.sources import SemanticScholarClient, OpenAlexClient, CrossrefClient, MultiSearchClient, _normalize_work_url
from tests.framework.test_research_versions import research


class Response(io.BytesIO):
    def __init__(self, body, url, *, status=200, headers=None):
        super().__init__(body)
        self.status, self.url, self.headers = status, url, headers or {}

    def geturl(self):
        return self.url


def opener(payload, calls, *, status=200, headers=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    def request(req, *, timeout):
        calls.append(req.full_url)
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "fixture HTTP status", headers or {}, io.BytesIO(body))
        return Response(body, req.full_url, status=status, headers=headers)
    return request


VALID = [
    (SemanticScholarClient, {"data": [{"paperId": "paper-1", "title": "A source fixture", "authors": [],
                                     "externalIds": {"ArXiv": "2401.01234v2"}, "url": "https://www.semanticscholar.org/paper/paper-1"}]}),
    (OpenAlexClient, {"results": [{"id": "https://openalex.org/W1", "title": "A source fixture", "authorships": [],
                                 "abstract_inverted_index": {"Traceable": [0], "metadata": [1]}}]}),
    (CrossrefClient, {"status": "ok", "message": {"items": [{"DOI": "10.fixture/a", "title": ["A source fixture"],
                                                           "URL": "https://doi.org/10.fixture/a", "issued": {"date-parts": [[2026]]}}]}}),
]


@pytest.mark.parametrize("client_type,payload", VALID)
def test_json_sources_record_real_response_and_reset_receipts(client_type, payload):
    calls = []
    client = client_type(opener=opener(payload, calls))
    works = client.search("中文来源 资源分配", max_results=2)
    assert len(works) == 1 and works[0].source == client.source
    receipt = client.last_receipts[0]
    assert receipt["status_code"] == 200 and receipt["parse_status"] == "valid_metadata"
    assert receipt["response_sha256"] == hashlib.sha256(json.dumps(payload).encode()).hexdigest()
    assert receipt["received_at"] and receipt["response_bytes"] > 0
    client.search("another bounded query", max_results=2)
    assert len(calls) == 2 and len(client.last_receipts) == 1
    assert client.last_receipts[0]["query"] == "another bounded query"
    if client_type is SemanticScholarClient:
        assert works[0].url == "https://arxiv.org/abs/2401.01234v2"
        assert works[0].source == "semantic_scholar" and works[0].external_id == "paper-1"
    if client_type is CrossrefClient:
        # A DOI stays a metadata link; this client does not invent a readable PDF.
        assert works[0].url == "https://doi.org/10.fixture/a"


def test_metadata_url_normalization_canonicalizes_http_doi_arxiv_and_fragments():
    assert _normalize_work_url("http://dx.doi.org/10.1145/3651890.3672274#sec1") == "https://doi.org/10.1145/3651890.3672274"
    assert _normalize_work_url("http://doi.org/10.52202/079017-4443") == "https://doi.org/10.52202/079017-4443"
    assert _normalize_work_url("http://arxiv.org/pdf/2410.15704#page=2") == "https://arxiv.org/abs/2410.15704"
    assert _normalize_work_url("https://proceedings.iclr.cc/paper.pdf#page=1") == "https://proceedings.iclr.cc/paper.pdf"
    assert _normalize_work_url("http://unverified.example.org/paper.pdf") == "http://unverified.example.org/paper.pdf"


@pytest.mark.parametrize("client_type", [SemanticScholarClient, OpenAlexClient, CrossrefClient])
@pytest.mark.parametrize("payload", [b"<html>not JSON</html>", {}])
def test_invalid_json_or_missing_result_array_is_not_zero_hits(client_type, payload):
    client = client_type(opener=opener(payload, []))
    with pytest.raises(FrameworkError) as refusal:
        client.search("traceable source")
    assert refusal.value.code == "search_parse_failed"
    assert client.last_receipts[0]["parse_status"] == "invalid"
    assert client.last_receipts[0]["error_code"] == "search_parse_failed"


def test_json_429_does_not_block_healthy_sources_and_next_query_skips_only_limited_source():
    limited, healthy, zero = [], [], []
    source = MultiSearchClient([
        SemanticScholarClient(opener=opener({"message": "rate limited"}, limited, status=429, headers={"Retry-After": "120"})),
        OpenAlexClient(opener=opener({"results": []}, zero)),
        CrossrefClient(opener=opener(VALID[2][1], healthy)),
    ])
    works = source.search("first source question")
    assert len(works) == 1 and len(limited) == len(healthy) == len(zero) == 1
    assert [r["status"] for r in source.source_results] == ["failed", "done", "done"]
    rate = source.source_results[0]["transport_receipts"][0]
    assert rate["status_code"] == 429 and rate["retry_after_seconds"] == 120 and rate["retry_at"] > 0
    assert "semantic_scholar" in source.disabled_sources
    works = source.search("second source question")
    assert len(works) == 1 and len(limited) == 1 and len(healthy) == len(zero) == 2
    assert source.source_results[0]["status"] == "unavailable"
    assert source.source_results[0]["transport_receipts"] == []
    assert len(source.last_receipts) == 2 and all(r["status_code"] == 200 for r in source.last_receipts)


@pytest.mark.parametrize("healthy", [False, True])
def test_actual_policy_partial_search_counts_only_verified_successful_sources(research, healthy):
    db, _, _ = research
    failed, succeeded = [], []
    source = MultiSearchClient([
        SemanticScholarClient(opener=opener({}, failed, status=429, headers={"Retry-After": "120"})),
        CrossrefClient(opener=opener(VALID[2][1] if healthy else {}, succeeded)),
    ])
    scout = ScoutRunner(db.path.parent, source, mode="fake", max_queries=1)
    try:
        with execution_scope(db, kind="scout", config={"mode": "fake"}, budget_microusd=100_000):
            result = scout.run("resource allocation observations", queries=["resource allocation observations"])
            if healthy:
                assert result["hits"] == 1
            else:
                assert result["hits"] == 0
        assert len(failed) == len(succeeded) == 1
        query = dict(db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
        if healthy:
            assert query["status"] == "partial"
            payload = json.loads(query["result"])
            assert len(payload["source_results"]) == 2
            assert payload["source_results"][0]["status"] == "failed"
            assert payload["source_results"][1]["status"] == "done"
            assert len(payload["source_results"][1]["works"]) == 1
        else:
            assert query["status"] == "failed"
    finally:
        scout.close()


def test_multi_search_clone_isolates_state_and_runtime_default_preloads_cooldown(tmp_path):
    from datetime import datetime, timezone
    from edara.framework.policy.runtime import _search
    from edara.framework.p1a.db import Database

    calls_a, calls_b = [], []
    base = MultiSearchClient([
        OpenAlexClient(opener=opener(VALID[1][1], calls_a)),
        CrossrefClient(opener=opener(VALID[2][1], calls_b)),
    ])
    c1 = base.clone(disabled_sources={"openalex"})
    c2 = base.clone(disabled_sources=())
    assert c1 is not base and c2 is not base
    assert c1.disabled_sources == {"openalex"} and c2.disabled_sources == set()
    w1 = c1.search("query one")
    assert len(w1) == 1 and len(calls_a) == 0 and len(calls_b) == 1
    assert base.last_receipts == [] and len(c1.last_receipts) == 1

    # Runtime default multi-source includes arxiv + openalex + crossref + semantic_scholar and preloads active 429 cooldowns.
    db = Database(tmp_path / "research.db")
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("job-429", "scout", "scout_query", "scout", "failed",
             json.dumps({"search_input": {"topic": "t", "query": "q"}}),
             json.dumps({"transport_receipts": [{"source": "openalex", "status_code": 429,
                                                 "received_at": now_iso, "retry_after_seconds": 600}]}),
             now_iso),
        )
        db.conn.commit()
        client = _search({"mode": "live"}, conn=db.conn)
        assert isinstance(client, MultiSearchClient)
        sources = [getattr(c, "source", "arxiv") for c in client.clients]
        assert sources == ["arxiv", "openalex", "crossref", "semantic_scholar"]
        assert "openalex" in client.disabled_sources and "arxiv" not in client.disabled_sources
    finally:
        db.close()


def test_openalex_and_crossref_mailto_and_api_key_configuration(monkeypatch):
    import httpx
    monkeypatch.setenv("OPENALEX_MAILTO", "pool@example.org")
    monkeypatch.setenv("OPENALEX_API_KEY", "oa-secret-key")
    monkeypatch.setenv("CROSSREF_MAILTO", "cr@example.org")

    oa_requests, cr_requests = [], []
    oa_payload = {"results": [{"id": "https://openalex.org/W1", "title": "OA", "publication_year": 2024,
                               "publication_date": "2024-03-04", "cited_by_count": 7,
                               "best_oa_location": {"pdf_url": "https://example.org/oa.pdf"}}]}
    cr_payload = {"status": "ok", "message": {"items": [{"DOI": "10.1000/cr", "title": ["CR"],
                                                         "URL": "https://doi.org/10.1000/cr",
                                                         "is-referenced-by-count": 3,
                                                         "issued": {"date-parts": [[2024, 5, 1]]}}]}}

    def oa_handler(request):
        oa_requests.append(request)
        return httpx.Response(200, json=oa_payload)

    def cr_handler(request):
        cr_requests.append(request)
        return httpx.Response(200, json=cr_payload)

    oa = OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0).clone()
    cr = CrossrefClient(transport=httpx.MockTransport(cr_handler), min_interval_seconds=0).clone()

    oa_works = oa.search("test")
    cr_works = cr.search("test")

    assert oa_requests[0].url.params["mailto"] == "pool@example.org"
    assert oa_requests[0].url.params["api_key"] == "oa-secret-key"
    assert oa_works[0].citation_count == 7
    assert oa_works[0].publication_date == "2024-03-04"
    assert oa_works[0].open_pdf_url == "https://example.org/oa.pdf"

    assert cr_requests[0].url.params["mailto"] == "cr@example.org"
    assert cr_requests[0].headers["user-agent"] == "E-DARA-scout/0.1 (mailto:cr@example.org)"
    assert cr_works[0].citation_count == 3
    assert cr_works[0].publication_date == "2024-05-01"
    assert cr_works[0].doi == "10.1000/cr"


def test_semantic_scholar_fields_batch_and_x_api_key_redirect_isolation(monkeypatch):
    import asyncio
    import httpx
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2-secret-key")
    sent = []

    def handler(request):
        sent.append((str(request.url), dict(request.headers), request.method))
        if request.url.host == "api.semanticscholar.org" and request.url.path == "/graph/v1/paper/search":
            return httpx.Response(302, headers={"location": "https://cdn.example.net/leaked"})
        if request.url.host == "cdn.example.net":
            return httpx.Response(200, json={
                "data": [{
                    "paperId": "p1",
                    "title": "S2 Paper",
                    "authors": [{"name": "Ada"}],
                    "year": 2024,
                    "publicationDate": "2024-06-01",
                    "citationCount": 42,
                    "openAccessPdf": {"url": "https://example.org/s2.pdf"},
                    "externalIds": {"DOI": "10.1000/s2"},
                    "url": "https://www.semanticscholar.org/paper/p1",
                }]
            })
        if request.url.path == "/graph/v1/paper/batch":
            body = json.loads(request.content.decode())
            items = [
                None if pid == "missing" else {
                    "paperId": pid,
                    "title": f"Title {pid}",
                    "authors": [],
                    "year": 2024,
                    "citationCount": 1,
                    "externalIds": {},
                    "url": f"https://www.semanticscholar.org/paper/{pid}",
                }
                for pid in body["ids"]
            ]
            return httpx.Response(200, json=items)
        return httpx.Response(404)

    s2 = SemanticScholarClient(transport=httpx.MockTransport(handler), min_interval_seconds=0)
    works = s2.search("test")
    assert len(works) == 1
    assert works[0].citation_count == 42
    assert works[0].open_pdf_url == "https://example.org/s2.pdf"
    assert works[0].publication_date == "2024-06-01"
    assert works[0].doi == "10.1000/s2"
    assert "citationCount" in sent[0][0] and "openAccessPdf" in sent[0][0] and "publicationDate" in sent[0][0]
    assert sent[0][1].get("x-api-key") == "s2-secret-key"
    assert "x-api-key" not in sent[1][1]

    # Batch chunking (> 500 IDs -> 2 POST calls) + filtering None entries
    ids = ["missing"] + [f"id-{i}" for i in range(501)]
    batch_works = asyncio.run(s2.afetch_batch(ids))
    assert len(batch_works) == 501
    assert len(s2.last_receipts) == 2
    assert all(r["parse_status"] == "valid_metadata" for r in s2.last_receipts)


def test_metadata_per_record_parse_isolation_keeps_valid_siblings():
    cr_payload = {
        "status": "ok",
        "message": {
            "items": [
                {"DOI": "10.1/bad", "title": [], "issued": None},
                {"DOI": "10.1/good1", "title": ["Good One"], "URL": "https://doi.org/10.1/good1", "issued": {"date-parts": [[]]}},
                {"DOI": "10.1/good2", "title": ["Good Two"], "URL": "https://doi.org/10.1/good2", "issued": None},
            ]
        },
    }
    cr = CrossrefClient(opener=opener(cr_payload, []))
    cr_works = cr.search("test")
    assert [w.title for w in cr_works] == ["Good One", "Good Two"]

    oa_payload = {
        "results": [
            {"id": "Wbad", "title": None},
            {"id": "Wgood", "title": "Valid OA", "authorships": [{"author": None}, {"author": {"display_name": "Ada"}}]},
        ]
    }
    oa = OpenAlexClient(opener=opener(oa_payload, []))
    oa_works = oa.search("test")
    assert len(oa_works) == 1 and oa_works[0].title == "Valid OA" and oa_works[0].authors == "Ada"

    s2_payload = {"data": [{"paperId": "bad", "title": ""}, {"paperId": "ok", "title": "Valid S2", "authors": None}]}
    s2 = SemanticScholarClient(opener=opener(s2_payload, []))
    s2_works = s2.search("test")
    assert len(s2_works) == 1 and s2_works[0].title == "Valid S2"


def test_metadata_retry_short_429_503_and_long_429_circuit_break_shared_across_clones(monkeypatch):
    import httpx
    monkeypatch.setattr("edara.framework.scout.sources.time.sleep", lambda s: None)

    oa_calls = 0
    def oa_handler(request):
        nonlocal oa_calls
        oa_calls += 1
        if oa_calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, content=b"short wait")
        if oa_calls == 2:
            return httpx.Response(503, content=b"transient")
        return httpx.Response(200, json=VALID[1][1])

    s2_calls = 0
    def s2_handler(request):
        nonlocal s2_calls
        s2_calls += 1
        return httpx.Response(429, headers={"Retry-After": "73921"}, content=b"long cooldown")

    base = MultiSearchClient([
        OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0),
        SemanticScholarClient(transport=httpx.MockTransport(s2_handler), min_interval_seconds=0),
    ])
    c1 = base.clone()
    c2 = base.clone()

    w1 = c1.search("q1")
    assert len(w1) == 1 and w1[0].source == "openalex"
    assert oa_calls == 3 and s2_calls == 1
    # Shared disabled_sources propagates to sibling clone when disabled_sources=None.
    assert "semantic_scholar" in c1.disabled_sources
    assert "semantic_scholar" in c2.disabled_sources
    assert "semantic_scholar" in base.disabled_sources

    w2 = c2.search("q2")
    assert len(w2) == 1 and s2_calls == 1
    assert c2.source_results[1]["status"] == "unavailable"


def test_arxiv_id_cascade_route_runs_arxiv_once_and_enriches_openalex():
    import asyncio
    import httpx
    from edara.framework.scout.sources import ArxivSearchClient
    from edara.framework.scout.query import _receipt_verified

    arxiv_atom = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><id>http://arxiv.org/abs/2401.12345v1</id>'
        b'<title>Cascade Retrieval Paper</title>'
        b'<summary>Resolved arXiv abstract.</summary>'
        b'<published>2024-01-22T00:00:00Z</published>'
        b'<author><name>Ada Lovelace</name></author></entry></feed>'
    )
    arxiv_calls, oa_urls = [], []

    def arxiv_handler(request):
        arxiv_calls.append(dict(request.url.params))
        return httpx.Response(200, content=arxiv_atom)

    def oa_handler(request):
        oa_urls.append(dict(request.url.params))
        if request.url.params.get("filter") == "doi:10.48550/arXiv.2401.12345":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={
            "results": [{
                "id": "https://openalex.org/W99",
                "title": "Cascade Retrieval Paper",
                "cited_by_count": 19,
                "publication_year": 2024,
            }]
        })

    multi = MultiSearchClient([
        ArxivSearchClient(transport=httpx.MockTransport(arxiv_handler), min_interval_seconds=0),
        OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0),
    ])
    works = asyncio.run(multi.asearch("arXiv:2401.12345"))
    assert len(arxiv_calls) == 1 and arxiv_calls[0]["id_list"] == "2401.12345"
    assert len(oa_urls) == 2
    assert oa_urls[0]["filter"] == "doi:10.48550/arXiv.2401.12345"
    assert oa_urls[1]["search"] == "Cascade Retrieval Paper"
    assert len(works) == 2
    oa_work = next(w for w in works if w.source == "openalex")
    assert oa_work.citation_count == 19
    assert oa_work.abstract == "Resolved arXiv abstract."
    assert oa_work.open_pdf_url == "https://arxiv.org/pdf/2401.12345v1"
    assert _receipt_verified(multi.source_results[0]["transport_receipts"], "arxiv")
    assert _receipt_verified(multi.source_results[1]["transport_receipts"], "openalex")


@pytest.mark.parametrize("fail_arxiv", [False, True])
def test_async_multi_search_client_live_receipt_verification_and_resume(tmp_path, fail_arxiv):
    import httpx
    from edara.framework.scout.query import verify_query_receipt
    from edara.framework.scout.sources import _ArxivCoordinator, build_default_multi_search_client

    arxiv_atom = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><id>http://arxiv.org/abs/2401.12345v1</id>'
        b'<title>Async Multi Receipt Paper</title>'
        b'<summary>Receipt verification check.</summary>'
        b'<published>2024-01-22T00:00:00Z</published>'
        b'<author><name>Ada Lovelace</name></author></entry></feed>'
    )
    calls = {"arxiv": 0, "openalex": 0}

    def handler(request):
        host = request.url.host
        if "arxiv.org" in host:
            calls["arxiv"] += 1
            if fail_arxiv:
                return httpx.Response(429, headers={"Retry-After": "120"}, content=b"limited")
            return httpx.Response(200, content=arxiv_atom)
        if "openalex.org" in host:
            calls["openalex"] += 1
            return httpx.Response(200, json=VALID[1][1])
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = build_default_multi_search_client(sources=("arxiv", "openalex"))
    for child in client.clients:
        child.transport = transport
        child.min_interval_seconds = 0
        if hasattr(child, "_coordinator"):
            child._coordinator = _ArxivCoordinator()

    runner = ScoutRunner(tmp_path / "work", client, mode="live", max_queries=1)
    try:
        with execution_scope(runner.db, kind="scout", config={"mode": "live"}, budget_microusd=100_000):
            first = runner._run("Async receipt topic", queries=["calibration"])
            assert first["status"] == ("partial" if fail_arxiv else "done")
            assert first["reused_queries"] == 0
            second = runner._run("Async receipt topic", queries=["calibration"])
            assert second["status"] == ("partial" if fail_arxiv else "done")
            assert second["reused_queries"] == 1
            jobs = {
                row["job_id"]: dict(row)
                for row in runner.db.fetchall("SELECT * FROM jobs WHERE kind='scout_query'")
            }
            assert len(jobs) == 1
            verified = verify_query_receipt(next(iter(jobs.values())), jobs, "live")
            assert verified["partial"] is fail_arxiv
            assert calls == {"arxiv": 1, "openalex": 1}

        # Second execution_scope reuses the prior query via reused_from when all sources succeeded.
        third = runner.run("Async receipt topic", queries=["calibration"])
        if fail_arxiv:
            assert third["status"] == "partial"
            assert third["reused_queries"] == 0
        else:
            assert third["status"] == "done"
            assert third["reused_queries"] == 1
            assert calls == {"arxiv": 1, "openalex": 1}
            jobs = {
                row["job_id"]: dict(row)
                for row in runner.db.fetchall("SELECT rowid, * FROM jobs WHERE kind='scout_query'")
            }
            assert len(jobs) == 2
            reused_row = max(jobs.values(), key=lambda r: r["rowid"])
            verified_reused = verify_query_receipt(reused_row, jobs, "live")
            assert verified_reused["partial"] is False
    finally:
        runner.close()


def test_disabled_arxiv_skips_arxiv_cascade_requests_in_sync_and_async(monkeypatch):
    import asyncio
    import httpx
    from edara.framework.scout.sources import ArxivSearchClient

    monkeypatch.setattr("edara.framework.scout.sources.time.sleep", lambda s: None)
    arxiv_requests: list[str] = []
    oa_requests: list[dict] = []

    def arxiv_handler(request):
        arxiv_requests.append(str(request.url))
        return httpx.Response(429, headers={"Retry-After": "120"}, content=b"limited")

    def oa_handler(request):
        oa_requests.append(dict(request.url.params))
        return httpx.Response(200, json={
            "results": [{
                "id": "https://openalex.org/W42",
                "title": "Direct OpenAlex Match",
                "publication_year": 2024,
            }]
        })

    # Explicit disabled_sources={"arxiv"} must issue 0 arXiv requests in both search() and asearch().
    sync_client = MultiSearchClient(
        [
            ArxivSearchClient(transport=httpx.MockTransport(arxiv_handler), min_interval_seconds=0),
            OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0),
        ],
        disabled_sources={"arxiv"},
    )
    sync_works = sync_client.search("arXiv:2401.12345")
    assert len(sync_works) == 1 and sync_works[0].source == "openalex"
    assert arxiv_requests == []
    assert len(oa_requests) == 1 and oa_requests[0]["filter"] == "doi:10.48550/arXiv.2401.12345"

    async_client = MultiSearchClient(
        [
            ArxivSearchClient(transport=httpx.MockTransport(arxiv_handler), min_interval_seconds=0),
            OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0),
        ],
        disabled_sources={"arxiv"},
    )
    async_works = asyncio.run(async_client.asearch("arXiv:2401.12345"))
    assert len(async_works) == 1 and async_works[0].source == "openalex"
    assert arxiv_requests == []
    assert len(oa_requests) == 2

    # Even without ArxivSearchClient configured, disabled_sources={"arxiv"} must block OpenAlex arXiv fallback.
    oa_only = MultiSearchClient(
        [OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0)],
        disabled_sources={"arxiv"},
    )
    assert len(oa_only.search("arXiv:2401.12345")) == 1
    assert len(asyncio.run(oa_only.asearch("arXiv:2401.12345"))) == 1
    assert arxiv_requests == []

    # After 429 circuit-break on arXiv, subsequent arXiv: query must not hit arXiv again via OpenAlex.
    cb_client = MultiSearchClient([
        ArxivSearchClient(transport=httpx.MockTransport(arxiv_handler), min_interval_seconds=0),
        OpenAlexClient(transport=httpx.MockTransport(oa_handler), min_interval_seconds=0),
    ])
    cb_client.search("arXiv:2401.12345")
    assert len(arxiv_requests) == 1 and "arxiv" in cb_client.disabled_sources
    cb_client.search("arXiv:2401.99999")
    assert len(arxiv_requests) == 1


def test_metadata_parsers_ignore_null_author_fields_without_none_string():
    from edara.framework.scout.sources import parse_arxiv

    cr_payload = {
        "status": "ok",
        "message": {
            "items": [{
                "DOI": "10.1/null-authors",
                "title": ["CR Null Author"],
                "URL": "https://doi.org/10.1/null-authors",
                "author": [
                    {"given": None, "family": "Doe"},
                    {"given": "Jane", "family": None},
                    {"given": None, "family": None},
                ],
                "issued": {"date-parts": [[2024]]},
            }]
        },
    }
    cr_works = CrossrefClient(opener=opener(cr_payload, [])).search("test")
    assert cr_works[0].authors == "Doe, Jane"
    assert "None" not in cr_works[0].authors

    oa_payload = {
        "results": [{
            "id": "https://openalex.org/Wnull",
            "title": "OA Null Author",
            "authorships": [
                {"author": {"display_name": None}},
                {"author": {"display_name": "Ada"}},
            ],
        }]
    }
    oa_works = OpenAlexClient(opener=opener(oa_payload, [])).search("test")
    assert oa_works[0].authors == "Ada"
    assert "None" not in oa_works[0].authors

    s2_payload = {
        "data": [{
            "paperId": "s2-null",
            "title": "S2 Null Author",
            "authors": [{"name": None}, {"name": "Grace"}],
        }]
    }
    s2_works = SemanticScholarClient(opener=opener(s2_payload, [])).search("test")
    assert s2_works[0].authors == "Grace"
    assert "None" not in s2_works[0].authors

    atom_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><id>http://arxiv.org/abs/2401.00001v1</id>'
        b'<title>Arxiv Empty Author</title>'
        b'<published>2024-01-01T00:00:00Z</published>'
        b'<author><name></name></author><author><name>Alan</name></author></entry></feed>'
    )
    arxiv_works = parse_arxiv(atom_xml)
    assert arxiv_works[0].authors == "Alan"


def test_offline_guard_assertion_error_does_not_sleep_or_poison_cooldown(monkeypatch):
    import asyncio
    import time
    import httpx
    from edara.framework.scout import sources as scout_sources
    from edara.framework.scout.sources import (
        ArxivSearchClient,
        AsyncMultiSearchClient,
        _ArxivCoordinator,
    )

    monkeypatch.setattr(scout_sources, "_SOURCE_NEXT_ALLOWED", {})
    coord = _ArxivCoordinator()

    def guard_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("framework acceptance attempted network access")

    guard_transport = httpx.MockTransport(guard_handler)

    base = AsyncMultiSearchClient([
        ArxivSearchClient(transport=guard_transport, min_interval_seconds=3.0, _coordinator=coord),
        OpenAlexClient(transport=guard_transport, min_interval_seconds=1.0),
        CrossrefClient(transport=guard_transport, min_interval_seconds=1.0),
        SemanticScholarClient(transport=guard_transport, min_interval_seconds=1.0),
    ])
    clones = [base, base.clone(), base.clone()]

    async def run_blocked_batch():
        t0 = time.monotonic()
        results = await asyncio.gather(
            *(c.asearch(f"blocked query {i}") for i, c in enumerate(clones))
        )
        return results, time.monotonic() - t0

    blocked_results, blocked_elapsed = asyncio.run(run_blocked_batch())
    assert blocked_elapsed < 0.5, f"Blocked batch slept on cooldown: {blocked_elapsed:.3f}s"
    assert all(works == [] for works in blocked_results)
    for clone in clones:
        assert [r["status"] for r in clone.source_results] == ["failed", "failed", "failed", "failed"]
        assert all(r["error_code"] == "search_failed" for r in clone.source_results)
    assert coord._inflight is False
    assert coord._next_allowed_at == 0.0
    assert scout_sources._SOURCE_NEXT_ALLOWED == {}

    # Also verify sync search under AssertionError does not advance cooldowns.
    t0 = time.monotonic()
    with pytest.raises(AssertionError, match="network access"):
        ArxivSearchClient(transport=guard_transport, min_interval_seconds=3.0, _coordinator=coord).search("sync blocked")
    with pytest.raises(AssertionError, match="network access"):
        OpenAlexClient(transport=guard_transport, min_interval_seconds=1.0).search("sync blocked")
    assert time.monotonic() - t0 < 0.5
    assert coord._inflight is False
    assert coord._next_allowed_at == 0.0
    assert scout_sources._SOURCE_NEXT_ALLOWED == {}

    # Subsequent valid MockTransport calls sharing coord / source slots must NOT be delayed by 3.0s / 1.0s.
    arxiv_atom = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><id>http://arxiv.org/abs/2401.12345v1</id>'
        b'<title>Unpoisoned Arxiv Paper</title>'
        b'<published>2024-01-22T00:00:00Z</published>'
        b'<author><name>Ada Lovelace</name></author></entry></feed>'
    )

    def ok_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "arxiv.org" in host:
            return httpx.Response(200, content=arxiv_atom)
        if "openalex.org" in host:
            return httpx.Response(200, json=VALID[1][1])
        if "crossref.org" in host:
            return httpx.Response(200, json=VALID[2][1])
        if "semanticscholar.org" in host:
            return httpx.Response(200, json=VALID[0][1])
        return httpx.Response(404)

    ok_transport = httpx.MockTransport(ok_handler)
    healthy = AsyncMultiSearchClient([
        ArxivSearchClient(transport=ok_transport, min_interval_seconds=3.0, _coordinator=coord),
        OpenAlexClient(transport=ok_transport, min_interval_seconds=1.0),
        CrossrefClient(transport=ok_transport, min_interval_seconds=1.0),
        SemanticScholarClient(transport=ok_transport, min_interval_seconds=1.0),
    ])

    t0 = time.monotonic()
    healthy_works = asyncio.run(healthy.asearch("unpoisoned query"))
    healthy_elapsed = time.monotonic() - t0
    assert healthy_elapsed < 0.5, f"Subsequent valid call was poisoned/delayed: {healthy_elapsed:.3f}s"
    assert {w.source for w in healthy_works} == {"arxiv", "openalex", "crossref", "semantic_scholar"}


def test_two_event_loop_cross_thread_cancellation_preserves_sibling_cooldown(monkeypatch):
    import asyncio
    import threading
    import time
    import httpx
    from edara.framework.scout import sources as scout_sources

    monkeypatch.setattr(scout_sources, "_SOURCE_NEXT_ALLOWED", {})

    interval = 0.30
    base_t = time.monotonic() + interval
    with scout_sources._SOURCE_RATE_GUARD:
        scout_sources._SOURCE_NEXT_ALLOWED["openalex"] = base_t

    def oa_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=VALID[1][1])

    transport = httpx.MockTransport(oa_handler)
    c1 = OpenAlexClient(transport=transport, min_interval_seconds=interval)
    c2 = c1.clone()

    t1_state: dict[str, object] = {}
    t1_ready = threading.Event()

    def thread1_main() -> None:
        async def _inner() -> None:
            t1_state["loop"] = asyncio.get_running_loop()
            task = asyncio.create_task(c1.asearch("thread one query"))
            t1_state["task"] = task
            t1_ready.set()
            try:
                await task
                t1_state["cancelled"] = False
            except asyncio.CancelledError:
                t1_state["cancelled"] = True

        asyncio.run(_inner())

    t2_works: list = []

    def thread2_main() -> None:
        t2_works.extend(asyncio.run(c2.asearch("thread two query")))

    t1 = threading.Thread(target=thread1_main, daemon=True)
    t2 = threading.Thread(target=thread2_main, daemon=True)
    t1.start()
    assert t1_ready.wait(timeout=2.0)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with scout_sources._SOURCE_RATE_GUARD:
            current = scout_sources._SOURCE_NEXT_ALLOWED.get("openalex", 0.0)
        if current >= base_t + interval - 0.02:
            break
        time.sleep(0.002)
    else:
        raise AssertionError("Thread 1 did not reserve its rate-limit slot in time")

    t2.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with scout_sources._SOURCE_RATE_GUARD:
            current = scout_sources._SOURCE_NEXT_ALLOWED.get("openalex", 0.0)
        if current >= base_t + (2 * interval) - 0.02:
            break
        time.sleep(0.002)
    else:
        raise AssertionError("Thread 2 did not advance _SOURCE_NEXT_ALLOWED in time")

    loop1 = t1_state["loop"]
    task1 = t1_state["task"]
    assert isinstance(loop1, asyncio.AbstractEventLoop)
    assert isinstance(task1, asyncio.Task)
    loop1.call_soon_threadsafe(task1.cancel)
    t1.join(timeout=2.0)
    assert not t1.is_alive()
    assert t1_state.get("cancelled") is True

    with scout_sources._SOURCE_RATE_GUARD:
        mid_allowed = scout_sources._SOURCE_NEXT_ALLOWED.get("openalex", 0.0)
    assert mid_allowed >= base_t + (2 * interval) - 0.01, (
        f"Cancelling Thread 1 clobbered Thread 2 reservation: base_t={base_t}, mid_allowed={mid_allowed}"
    )

    t2.join(timeout=2.0)
    assert not t2.is_alive()
    assert len(t2_works) == 1
    with scout_sources._SOURCE_RATE_GUARD:
        final_allowed = scout_sources._SOURCE_NEXT_ALLOWED.get("openalex", 0.0)
    assert final_allowed >= base_t + (2 * interval) - 0.01
