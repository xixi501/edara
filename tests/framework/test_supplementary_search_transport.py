from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.scout.sources import ArxivSearchClient, parse_arxiv, _retry_after
from edara.framework.scout.runner import ScoutRunner, search_history, _source_identity, _sha, _canonical


EMPTY = b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Search results</title></feed>'
PAPER = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2302.04222v1</id><title>A generic measurement study</title>
<summary>Original metadata</summary><published>2023-02-08</published></entry></feed>'''
ERROR = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/api/errors#bad_query</id><title>Error</title><summary>Invalid query</summary></entry></feed>'''


def client(handler):
    return ArxivSearchClient(transport=httpx.MockTransport(handler), min_interval_seconds=0)


def test_chinese_query_performs_actual_get_and_records_wire_response():
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(200, content=PAPER)
    search = client(respond)
    works = search.search("低概率事件预测")
    assert len(works) == 1 and len(sent) == 1
    assert sent[0].method == "GET" and "低概率事件预测" in sent[0].url.params["search_query"]
    receipt = search.last_receipts[0]
    assert receipt["query"] == sent[0].url.params["search_query"]
    assert receipt["url"] == str(sent[0].url) and receipt["source"] == "arxiv"
    assert receipt["status_code"] == 200 and receipt["parse_status"] == "valid_atom"
    assert receipt["response_bytes"] == len(PAPER) and receipt["response_sha256"] == hashlib.sha256(PAPER).hexdigest()


@pytest.mark.parametrize("query", ["", "  ", "!!!", "the and of"])
def test_empty_or_unsearchable_query_fails_and_does_not_reuse_previous_receipt(query):
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(200, content=PAPER)
    search = client(respond)
    search.search("calibration")
    assert search.last_receipts
    with pytest.raises(FrameworkError) as failure:
        search.search(query)
    assert failure.value.code == "search_query_invalid"
    assert search.last_receipts == [] and len(sent) == 1


def test_valid_empty_feed_is_completed_with_receipt_and_cached_query_never_gets_again(tmp_path):
    sent = []
    def respond(request):
        sent.append(str(request.url))
        return httpx.Response(200, content=EMPTY)
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live", max_queries=2)
    try:
        first = runner.run("A generic research topic", ["calibration"])
        assert first["status"] == "done" and first["hits"] == 0 and len(sent) == 1
        original = search_history(runner.db.conn)[0]
        receipts = original["result"]["transport_receipts"]
        assert original["status"] == "done" and receipts[0]["parse_status"] == "valid_atom"
        second = runner.run("A generic research topic", ["calibration"])
        assert second["reused_queries"] == 1 and len(sent) == 1
        assert second["query_results"][0]["transport_receipts"] == receipts
        assert second["query_results"][0]["reused_from"] == original["job_id"]
        assert search_history(runner.db.conn)[0]["result"] == original["result"]
    finally:
        runner.close()


@pytest.mark.parametrize("status,body,code", [(503, b"unavailable", "search_http_error"),
    (200, b"<html><body>rate limit</body></html>", "search_parse_failed"),
    (200, b"not xml", "search_parse_failed"), (200, ERROR, "search_provider_error"),
    (200, b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Missing paper identity</title></entry></feed>', "search_parse_failed")])
def test_bad_http_or_provider_content_never_records_completed_zero_hit(tmp_path, monkeypatch, status, body, code):
    sent = []
    def respond(request):
        sent.append(str(request.url))
        return httpx.Response(status, content=body)
    monkeypatch.setattr("edara.framework.scout.sources.time.sleep", lambda seconds: None)
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live")
    try:
        result = runner.run("A generic topic", ["calibration"])
        saved = search_history(runner.db.conn)
        expected_sends = 2 if status == 503 else 1
        assert result["status"] == "partial" and len(sent) == expected_sends
        assert len(saved) == 1 and saved[0]["status"] == "failed"
        receipt = saved[0]["result"]["transport_receipts"][0]
        assert receipt["error_code"] == code
        assert receipt["response_sha256"] == hashlib.sha256(body).hexdigest()
        assert not any(value["status"] == "done" for value in saved)
    finally:
        runner.close()


def test_all_actual_query_variants_are_preserved_and_receipts_reset():
    queries = []
    def respond(request):
        queries.append(request.url.params["search_query"])
        return httpx.Response(200, content=EMPTY)
    search = client(respond)
    assert search.search("forecast calibration") == []
    assert queries == ["all:forecast OR all:calibration", "all:forecast all:calibration"]
    assert [receipt["query"] for receipt in search.last_receipts] == queries
    search.search("measurement")
    assert len(search.last_receipts) == 1 and search.last_receipts[0]["query"] == "all:measurement"


def test_connection_failure_has_attempt_receipts_without_fabricated_response(tmp_path, monkeypatch):
    sent = []
    def fail(request):
        sent.append(request)
        raise httpx.ConnectError("fixture connection failed", request=request)
    monkeypatch.setattr("edara.framework.scout.sources.time.sleep", lambda seconds: None)
    runner = ScoutRunner(tmp_path / "work", client(fail), mode="live")
    try:
        result = runner.run("A generic topic", ["calibration"])
        receipts = search_history(runner.db.conn)[0]["result"]["transport_receipts"]
        assert result["status"] == "partial" and len(sent) == len(receipts) == 2
        assert all(value["status_code"] is None and value["response_sha256"] is None and value["response_bytes"] == 0 for value in receipts)
    finally:
        runner.close()


def test_legacy_empty_result_is_not_fabricated_into_transport_proof(tmp_path):
    from edara.framework.p1a.db import now
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(200, content=EMPTY)
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live")
    try:
        request = {"topic": "A generic topic", "query": "calibration", "source": _source_identity(runner.search_client),
                   "mode": "live", "max_results": 4}
        old_result = {"works": [], "hit_ids": [], "errors": []}
        runner.db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("legacy-search", "scout", "scout_query", "scout", "done",
             json.dumps({"search_input": request, "query_key": _sha(_canonical(request)), "directions": []}), json.dumps(old_result), now()))
        runner.db.conn.commit()
        result = runner.run("A generic topic", ["calibration"])
        assert result["reused_queries"] == 0 and len(sent) == 1
        old = runner.db.fetchone("SELECT status,result FROM jobs WHERE job_id='legacy-search'")
        assert old["status"] == "done" and json.loads(old["result"]) == old_result
        assert result["query_results"][0]["transport_receipts"][0]["parse_status"] == "valid_atom"
    finally:
        runner.close()


def test_429_stops_batch_after_one_send_and_later_query_keeps_original_failure(tmp_path):
    sent = []
    def respond(request):
        sent.append(request)
        if len(sent) == 1:
            return httpx.Response(429, content=b"rate limited", headers={"Retry-After": "120"})
        return httpx.Response(200, content=PAPER)
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live", max_queries=8)
    queries = ["calibration", "measurement", "uncertainty", "forecast", "evaluation", "replication", "prediction", "assessment"]
    try:
        result = runner.run("A generic topic", queries)
        assert len(sent) == 1 and result["status"] == "source_unavailable"
        assert result["attempted_queries"] == 1 and result["skipped_queries"] == queries[1:]
        original = search_history(runner.db.conn)[0]
        assert original["status"] == "failed" and original["error"]
        assert result["query_results"][0]["job_id"] == original["job_id"]
        receipt = original["result"]["transport_receipts"][0]
        stamp = datetime.fromisoformat(receipt["received_at"]).timestamp()
        assert receipt["status_code"] == 429 and receipt["retry_after_raw"] == "120"
        assert receipt["retry_after_seconds"] == 120 and receipt["retry_after_basis"] == "retry_after_seconds"
        assert result["retry_at"] == receipt["retry_at"] == stamp + 120
        assert receipt["response_sha256"] == hashlib.sha256(b"rate limited").hexdigest()
        assert original["result"]["status"] == "source_unavailable"
        # An explicitly dispatched later query is a new job. Nothing in the
        # client or failed batch automatically retries or rewrites this failure.
        later = runner.run("A generic topic", [queries[0]])
        history = search_history(runner.db.conn)
        assert len(sent) == 2 and later["status"] == "done"
        assert len(history) == 2 and history[0] == original
        assert history[1]["job_id"] != original["job_id"]
        cached = runner.run("A generic topic", [queries[0]])
        assert cached["reused_queries"] == 1 and len(sent) == 2
        assert search_history(runner.db.conn)[0] == original
    finally:
        runner.close()


def test_429_preserves_previous_successful_query_results(tmp_path):
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(200, content=PAPER) if len(sent) == 1 else httpx.Response(
            429, content=b"rate limited", headers={"Retry-After": "60"})
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live", max_queries=3)
    try:
        result = runner.run("A generic topic", ["calibration", "measurement", "uncertainty"])
        assert result["status"] == "source_unavailable" and len(sent) == 2
        assert result["hits"] == 1 and len(result["literature_hits"]) == 1
        assert result["attempted_queries"] == 2 and result["skipped_queries"] == ["uncertainty"]
        assert len(result["query_results"]) == 2
        assert [item["status"] for item in search_history(runner.db.conn)] == ["done", "failed"]
    finally:
        runner.close()


@pytest.mark.parametrize("header,basis", [(None, "fallback_missing"), ("invalid", "fallback_invalid")])
def test_429_missing_or_invalid_retry_after_is_explicit_default_not_fake_zero_hits(tmp_path, header, basis):
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(429, content=b"rate limited", headers={} if header is None else {"Retry-After": header})
    runner = ScoutRunner(tmp_path / "work", client(respond), mode="live", max_queries=2)
    try:
        result = runner.run("A generic topic", ["calibration", "measurement"])
        receipt = result["query_results"][0]["transport_receipts"][0]
        assert len(sent) == 1 and result["status"] == "source_unavailable"
        assert receipt["retry_after_seconds"] is None and receipt["retry_after_basis"] == basis
        assert receipt["retry_after_raw"] == header
        assert result["retry_at"] == datetime.fromisoformat(receipt["received_at"]).timestamp() + 300
        assert search_history(runner.db.conn)[0]["status"] == "failed"
    finally:
        runner.close()


def test_429_http_date_is_parsed_relative_to_original_received_time():
    until = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
    search = client(lambda request: httpx.Response(429, headers={"Retry-After": format_datetime(until, usegmt=True)}))
    with pytest.raises(FrameworkError) as failure:
        search.search("calibration")
    assert failure.value.code == "search_http_error"
    receipt = search.last_receipts[0]
    assert receipt["retry_after_basis"] == "retry_after_date"
    assert isinstance(receipt["retry_after_seconds"], int) and 0 < receipt["retry_after_seconds"] <= 300
    assert until.timestamp() <= receipt["retry_at"] < until.timestamp() + 1


@pytest.mark.parametrize("header,expected,basis", [
    ("0", 0, "retry_after_seconds"), ("-1", None, "fallback_invalid"),
    ("1.5", None, "fallback_invalid"), ("10, 20", None, "fallback_invalid"),
    ("9" * 5000, None, "fallback_invalid"),
    ("Thu, 15 Oct 2026 00:02:00 GMT, 900", None, "fallback_invalid"),
    ("Wed, 14 Oct 2026 23:59:00 GMT", 0, "retry_after_date"),
])
def test_retry_after_rejects_ambiguous_remote_headers(header, expected, basis):
    received_at = datetime(2026, 10, 15, tzinfo=timezone.utc).timestamp()
    assert _retry_after(header, received_at) == (expected, basis)


def test_multi_source_keeps_healthy_source_after_arxiv_429_and_records_each_result(tmp_path):
    from edara.framework.scout.sources import CrossrefClient, MultiSearchClient
    sent = {"arxiv": [], "crossref": []}
    def limited(request):
        sent["arxiv"].append(request)
        return httpx.Response(429, content=b"limited", headers={"Retry-After": "120"})
    class MetadataResponse(io.BytesIO):
        status = 200
        headers = {}
        def geturl(self):
            return sent["crossref"][-1].full_url
    def available(request, timeout):
        sent["crossref"].append(request)
        return MetadataResponse(json.dumps({"status": "ok", "message": {"items": []}}).encode())
    search = MultiSearchClient([client(limited), CrossrefClient(opener=available)])
    runner = ScoutRunner(tmp_path / "work", search, mode="live", max_queries=2)
    try:
        result = runner.run("A generic topic", ["calibration", "measurement"])
        assert result["status"] == "partial" and result["skipped_queries"] == []
        assert len(sent["arxiv"]) == 1 and len(sent["crossref"]) == 2
        history = search_history(runner.db.conn)
        assert len(history) == 2 and all(item["status"] == "partial" for item in history)
        first, second = (item["result"]["source_results"] for item in history)
        assert [(item["source"], item["status"]) for item in first] == [("arxiv", "failed"), ("crossref", "done")]
        assert [(item["source"], item["status"]) for item in second] == [("arxiv", "unavailable"), ("crossref", "done")]
        assert second[0]["transport_receipts"] == []
        assert second[1]["transport_receipts"][0]["parse_status"] == "valid_metadata"
        assert result["query_results"][0]["source_results"] == first
    finally:
        runner.close()


def test_completed_metadata_source_cache_keeps_original_receipts_without_request(tmp_path):
    from edara.framework.scout.sources import CrossrefClient, MultiSearchClient
    sent = []
    class MetadataResponse(io.BytesIO):
        status = 200
        headers = {}
        def geturl(self):
            return sent[-1].full_url
    def available(request, timeout):
        sent.append(request)
        return MetadataResponse(b'{"status":"ok","message":{"items":[]}}')
    runner = ScoutRunner(tmp_path / "work", MultiSearchClient([CrossrefClient(opener=available)]), mode="live")
    try:
        first = runner.run("A generic topic", ["calibration"])
        original = search_history(runner.db.conn)[0]
        second = runner.run("A generic topic", ["calibration"])
        assert first["status"] == second["status"] == "done" and len(sent) == 1
        assert second["reused_queries"] == 1
        assert second["query_results"][0]["source_results"] == first["query_results"][0]["source_results"]
        assert search_history(runner.db.conn)[0] == original
    finally:
        runner.close()


@pytest.mark.parametrize("query,expected_id", [
    ("arXiv:2401.12345", "2401.12345"),
    ("10.48550/arXiv.2401.12345v2", "2401.12345v2"),
    ("https://arxiv.org/abs/2401.12345", "2401.12345"),
])
def test_arxiv_id_query_uses_id_list_parameter(query, expected_id):
    sent = []
    def respond(request):
        sent.append(request)
        return httpx.Response(200, content=PAPER)
    search = client(respond)
    works = search.search(query)
    assert len(works) == 1 and len(sent) == 1
    assert sent[0].url.params["id_list"] == expected_id
    assert "search_query" not in sent[0].url.params
    assert search.last_receipts[0]["query"] == f"id_list:{expected_id}"


@pytest.mark.parametrize("status,headers", [
    (503, {}),
    (429, {"Retry-After": "1"}),
])
def test_arxiv_bounded_retry_succeeds_on_transient_503_and_short_429(monkeypatch, status, headers):
    sent = []
    def respond(request):
        sent.append(request)
        if len(sent) == 1:
            return httpx.Response(status, content=b"transient", headers=headers)
        return httpx.Response(200, content=PAPER)
    monkeypatch.setattr("edara.framework.scout.sources.time.sleep", lambda seconds: None)
    search = client(respond)
    works = search.search("calibration")
    assert len(works) == 1 and len(sent) == 2
    assert search.last_receipts[0]["status_code"] == status
    assert search.last_receipts[1]["status_code"] == 200
    assert search.last_receipts[1]["parse_status"] == "valid_atom"


def test_arxiv_clones_serialize_requests_across_concurrent_asyncio_gather():
    import asyncio
    import time
    from edara.framework.scout.sources import MultiSearchClient

    in_flight = 0
    max_in_flight = 0
    request_times: list[float] = []

    async def handler(request):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        request_times.append(time.monotonic())
        try:
            await asyncio.sleep(0.01)
            return httpx.Response(200, content=PAPER)
        finally:
            in_flight -= 1

    base = MultiSearchClient([
        ArxivSearchClient(transport=httpx.MockTransport(handler), min_interval_seconds=0.05)
    ])
    clones = [base.clone() for _ in range(8)]

    async def run_all():
        return await asyncio.gather(*(c.asearch(f"query {idx}") for idx, c in enumerate(clones)))

    results = asyncio.run(run_all())
    assert len(results) == 8 and all(len(w) == 1 for w in results)
    assert max_in_flight == 1
    assert len(request_times) == 8
    gaps = [request_times[i] - request_times[i - 1] for i in range(1, len(request_times))]
    assert all(gap >= 0.045 for gap in gaps), f"Expected serial >=0.05s spacing, got {gaps}"
