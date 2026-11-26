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

    # Runtime default multi-source includes arxiv + openalex + crossref and preloads active 429 cooldowns.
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
        assert sources == ["arxiv", "openalex", "crossref"]
        assert "openalex" in client.disabled_sources and "arxiv" not in client.disabled_sources
    finally:
        db.close()
