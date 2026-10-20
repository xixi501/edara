import asyncio
import base64
import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.literature import FixtureParser, FixtureTransport, LocalImportTransport
from edara.framework.providers.literature import normalize_search, validate_pdf_response


@pytest.mark.parametrize("provider,raw,doi,arxiv,version", [
    ("crossref", {"message": {"items": [{"DOI": "https://doi.org/10.1234/ABC", "title": ["Same title"],
        "link": [{"URL": "https://example.org/p.pdf", "content-type": "application/pdf"}]}]}}, "10.1234/abc", None, None),
    ("openalex", {"results": [{"id": "https://openalex.org/W1", "display_name": "Same title", "doi": "10.1234/abc",
        "abstract_inverted_index": {"Condition": [0], "C": [1]}, "best_oa_location": {"pdf_url": "https://example.org/p.pdf"}}]}, "10.1234/abc", None, None),
    ("semantic_scholar", {"data": [{"paperId": "p1", "title": "Same title", "externalIds": {"ArXiv": "2401.12345v2"}}]}, None, "2401.12345", "v2"),
    ("arxiv", '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://arxiv.org/abs/2401.12345v3</id><title>Same title</title><summary>Condition C</summary><author><name>A</name></author><link title="pdf" href="https://arxiv.org/pdf/2401.12345v3"/></entry></feed>', None, "2401.12345", "v3"),
])
def test_raw_provider_normalization(provider, raw, doi, arxiv, version):
    candidate, = normalize_search(provider, raw)
    assert (candidate.doi, candidate.arxiv_id, candidate.version) == (doi, arxiv, version)
    assert candidate.title == "Same title"


@pytest.mark.parametrize("provider,raw", [("crossref", {}), ("openalex", {"results": [{}]}),
                                          ("semantic_scholar", []), ("arxiv", "<broken>")])
def test_malformed_protocol_is_explicit(provider, raw):
    with pytest.raises(FrameworkError, match="protocol"):
        normalize_search(provider, raw)


def test_titles_never_deduplicate_and_empty_stays_empty():
    raw = {"message": {"items": [{"DOI": "10.1234/a", "title": ["Same"]}, {"DOI": "10.1234/b", "title": ["Same"]}]}}
    assert len(normalize_search("crossref", raw)) == 2
    assert normalize_search("crossref", {"message": {"items": []}}) == ()


def test_source_bound_fulltext_and_explicit_fixture():
    raw = b"%PDF-1.4\nfixture-only\n%%EOF"
    transport = FixtureTransport(documents={"https://example.org/a.pdf": raw})
    payload = asyncio.run(transport.fetch("s1", "https://example.org/a.pdf"))
    assert validate_pdf_response(payload, "s1", "https://example.org/a.pdf") == raw
    with pytest.raises(FrameworkError, match="bound"):
        validate_pdf_response(payload, "other", "https://example.org/a.pdf")
    with pytest.raises(FrameworkError, match="No offline fixture"):
        asyncio.run(transport.fetch("s1", "https://example.org/b.pdf"))


@pytest.mark.parametrize("update", [
    {"content_type": "text/html"}, {"final_url": "file:///secrets.pdf"},
    {"redirects": ["http://example.org/plain.pdf"]}, {"sha256": "0" * 64},
    {"body_base64": "!!!!"}, {"status": "failed", "error": "not_found"},
    {"redirects": None}, {"final_url": 42}, {"content_type": None},
])
def test_invalid_fetch_is_not_parsed(update):
    raw = b"%PDF-1.4\nfixture-only\n%%EOF"
    payload = {"source_id": "s1", "requested_url": "https://example.org/a.pdf", "final_url": "https://example.org/a.pdf",
        "redirects": [], "content_type": "application/pdf", "body_base64": base64.b64encode(raw).decode(),
        "sha256": hashlib.sha256(raw).hexdigest(), **update}
    with pytest.raises(FrameworkError):
        validate_pdf_response(payload, "s1", "https://example.org/a.pdf")


def test_complete_fixture_positions_and_tail_are_preserved():
    text = "Repeated.\n\n" + "A" * 40000 + "\fRepeated.\n\nTAIL COUNTEREVIDENCE"
    result = FixtureParser({b"synthetic": text}).parse(b"synthetic")
    assert result.text == text
    assert [(span.page, text[span.start:span.end]) for span in result.spans if text[span.start:span.end] == "Repeated."] == [(1, "Repeated."), (2, "Repeated.")]
    assert text[result.spans[-1].start:result.spans[-1].end] == "TAIL COUNTEREVIDENCE"
    assert all(span.origin == "fixture" for span in result.spans)
    assert result.parser.name == "fixture"


def test_local_import_is_byte_bound_and_has_no_worker_path(tmp_path):
    raw = b"%PDF-1.4\nexplicit local fixture\n%%EOF"
    file = tmp_path / "explicit.pdf"
    file.write_bytes(raw)
    transport = LocalImportTransport.from_local_pdf(file, "Imported source")
    result = asyncio.run(transport.search("local", "local PDF"))
    candidate, = normalize_search("local", result)
    assert candidate.record_id == hashlib.sha256(raw).hexdigest()
    assert str(tmp_path) not in str(result)
    payload = asyncio.run(transport.fetch("s1", candidate.pdf_url))
    assert validate_pdf_response(payload, "s1", candidate.pdf_url) == raw


def test_fixture_parser_identity_binds_visible_text():
    first = FixtureParser({b"same bytes": "Supported condition."}).parse(b"same bytes")
    second = FixtureParser({b"same bytes": "Contradicted condition."}).parse(b"same bytes")
    assert first.parser != second.parser
