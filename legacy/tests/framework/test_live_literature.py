"""Real transport code against fixed HTTP responses; external sockets stay disabled."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RetrievalPolicy
from edara.framework.providers import live_literature
from edara.framework.providers.literature import normalize_search, validate_pdf_response
from edara.framework.providers.live_literature import LiveLiteratureTransport, authorized_candidates, identity_hashes


FEED = b'''<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2601.12345v2</id><title>Source mechanism and limits</title>
<author><name>A Researcher</name></author><summary>Read the original conditions.</summary>
<link title="pdf" type="application/pdf" href="http://arxiv.org/pdf/2601.12345v2"/>
</entry></feed>'''
PDF = b"%PDF-1.7\nKnown authorized content\n%%EOF"


def mock_http(monkeypatch, handler):
    client = httpx.AsyncClient
    calls, settings = [], []
    def receive(request):
        calls.append(request)
        status, headers, body = handler(request)
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))
    def factory(**kwargs):
        settings.append(kwargs)
        return client(**{**kwargs, "transport": httpx.MockTransport(receive)})
    monkeypatch.setattr(live_literature.httpx, "AsyncClient", factory)
    return calls, settings


def test_arxiv_uses_native_atom_request_and_retains_original_response(monkeypatch):
    calls, settings = mock_http(monkeypatch, lambda request: (200, {"content-type": "application/atom+xml"}, FEED))
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy()).search("arxiv", '"source mechanism" limits'))
    assert len(calls) == 1 and calls[0].url.host == "export.arxiv.org"
    query = parse_qs(calls[0].url.query.decode())
    assert query["search_query"] == ['all:"source mechanism" AND all:"limits"']
    assert query["max_results"] == ["20"]
    assert result["cost_microusd"] == 0
    assert base64.b64decode(result["raw_http"][0]["body_base64"]) == FEED
    candidate = result["payload"]["authorized_candidates"][0]
    assert candidate["arxiv_id"] == "2601.12345" and candidate["version"] == "v2"
    assert candidate["pdf_url"] == "https://arxiv.org/pdf/2601.12345v2"
    assert settings[0]["follow_redirects"] is False and settings[0]["trust_env"] is False
    assert "authorization" not in calls[0].headers


def test_forbidden_source_is_removed_from_model_catalog_but_raw_is_preserved(monkeypatch):
    candidate = normalize_search("arxiv", FEED.decode())[0]
    forbidden = tuple(identity_hashes(candidate))
    policy = RetrievalPolicy(forbidden_identity_hashes=forbidden)
    mock_http(monkeypatch, lambda request: (200, {}, FEED))
    result = asyncio.run(LiveLiteratureTransport(policy).search("arxiv", "source"))
    assert result["payload"]["authorized_candidates"] == []
    assert authorized_candidates(policy, "arxiv", result["payload"]["raw"]) == ()
    assert base64.b64decode(result["raw_http"][0]["body_base64"]) == FEED
    with pytest.raises(FrameworkError) as blocked:
        asyncio.run(LiveLiteratureTransport(policy).fetch("source", "https://arxiv.org/pdf/2601.12345v2"))
    assert blocked.value.code == "source_denied"


def test_crossref_is_metadata_only_and_uses_explicit_bibliographic_query(monkeypatch):
    body = json.dumps({"message": {"items": [{"DOI": "10.1234/example", "title": ["Exact public reference"], "author": []}]}}).encode()
    calls, _ = mock_http(monkeypatch, lambda request: (200, {"content-type": "application/json"}, body))
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy(contact="operator@example.org")).search("crossref", "Exact public reference"))
    assert calls[0].url.host == "api.crossref.org"
    assert parse_qs(calls[0].url.query.decode())["query.bibliographic"] == ["Exact public reference"]
    candidate = result["payload"]["authorized_candidates"][0]
    assert candidate["doi"] == "10.1234/example" and candidate["pdf_url"] is None
    assert result["raw_http"][0]["request"]["method"] == "GET"


@pytest.mark.parametrize("provider,body", [("arxiv", b"broken XML"), ("crossref", b"{broken JSON"), ("crossref", b"\xff\x80")])
def test_invalid_metadata_is_returned_for_capture_before_format_rejection(monkeypatch, provider, body):
    calls, _ = mock_http(monkeypatch, lambda request: (200, {}, body))
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy()).search(provider, "public topic"))
    assert len(calls) == 1
    assert result["payload"]["diagnostic"] and not result["payload"]["authorized_candidates"]
    assert base64.b64decode(result["raw_http"][0]["body_base64"]) == body


def test_pdf_binding_preserves_each_explicit_redirect_and_full_bytes(monkeypatch):
    def response(request):
        if request.url.host == "export.arxiv.org":
            return 302, {"location": "https://arxiv.org/pdf/2601.12345v2"}, b"redirect"
        return 200, {"content-type": "application/pdf"}, PDF
    calls, _ = mock_http(monkeypatch, response)
    initial = "https://export.arxiv.org/pdf/2601.12345v2"
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy()).fetch("bound-source", initial))
    assert len(calls) == len(result["raw_http"]) == 2
    assert result["payload"]["redirects"] == ["https://arxiv.org/pdf/2601.12345v2"]
    assert validate_pdf_response(result["payload"], "bound-source", initial) == PDF
    assert result["payload"]["sha256"] == hashlib.sha256(PDF).hexdigest()


def test_redirect_outside_public_grant_is_saved_without_contacting_destination(monkeypatch):
    calls, _ = mock_http(monkeypatch, lambda request: (302, {"location": "http://127.0.0.1/private"}, b"redirect refused"))
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy()).fetch("source", "https://arxiv.org/pdf/2601.12345"))
    assert len(calls) == 1 and result["payload"]["status"] == "fetch_failed"
    assert result["payload"]["error"] == "redirect_outside_source_grant"
    assert base64.b64decode(result["raw_http"][0]["body_base64"]) == b"redirect refused"


@pytest.mark.parametrize("url", ["https://127.0.0.1/private", "https://localhost/private", "https://evil.example/pdf", "https://key:secret@arxiv.org/pdf/2601.12345"])
def test_unapproved_or_private_pdf_destination_fails_before_any_network(monkeypatch, url):
    calls, _ = mock_http(monkeypatch, lambda request: (200, {}, PDF))
    with pytest.raises(FrameworkError):
        asyncio.run(LiveLiteratureTransport(RetrievalPolicy()).fetch("source", url))
    assert calls == []


def test_oversized_or_nonpdf_content_is_not_silently_truncated_into_a_document(monkeypatch):
    calls, _ = mock_http(monkeypatch, lambda request: (200, {"content-type": "application/pdf"}, PDF))
    result = asyncio.run(LiveLiteratureTransport(RetrievalPolicy(max_pdf_bytes=10)).fetch("source", "https://arxiv.org/pdf/2601.12345"))
    assert len(calls) == 1 and result["payload"]["error"] == "response_size_limit"
    assert result["raw_http"][0]["body_complete"] is False
    with pytest.raises(FrameworkError):
        validate_pdf_response(result["payload"], "source", "https://arxiv.org/pdf/2601.12345")


def test_title_identity_hash_normalizes_only_case_and_whitespace():
    first = {"provider": "crossref", "record_id": "a", "title": "  Real  Paper "}
    same = {**first, "record_id": "b", "title": "real paper"}
    different = {**first, "record_id": "c", "title": "A similar real paper"}
    assert identity_hashes(first) == identity_hashes(same)
    assert identity_hashes(first).isdisjoint(identity_hashes(different))
