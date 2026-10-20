"""Crossref work lists can contain legitimate grant metadata without title[]."""
from copy import deepcopy
import asyncio
import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import SourceCandidate
from edara.framework.providers.literature import normalize_search
from edara.framework.literature import FixtureParser, LiteratureService
from edara.framework.providers import live_literature
from edara.framework.providers.live_literature import LiveLiteratureTransport
from edara.framework.storage.async_calls import AsyncCalls
from test_live_literature_authorization import repository, grant as authorize_task


def article(index):
    return {"DOI": f"10.1234/paper-{index}", "type": "journal-article", "title": [f"Reported paper {index}"],
        "author": [{"given": "Ada", "family": "Researcher"}], "abstract": "Original deposited abstract.",
        "link": [{"URL": f"https://papers.invalid/{index}.pdf", "content-type": "application/pdf"}],
        "license": [{"URL": "https://licenses.invalid/explicit"}]}


def grant():
    return {"DOI": "10.1234/grant-a", "type": "grant", "URL": "https://doi.org/10.1234/grant-a",
        "award": "GRANT-1", "publisher": "Explicit Funder", "resource": {"primary": {"URL": "https://grants.invalid/a"}},
        "project": [{"project-title": [{"title": "A deposited research project"}],
            "funding": [{"type": "grant", "funder": {"name": "Explicit Funder"}}]}]}


@pytest.mark.parametrize("position", [8, 14])
def test_mixed_twenty_item_response_preserves_all_candidates_and_grant_type(position):
    items = [article(index) for index in range(20)]
    items[position] = grant()
    raw = {"status": "ok", "message-type": "work-list", "message": {"items": items}}
    before = deepcopy(raw)
    result = normalize_search("crossref", raw)
    assert len(result) == 20 and raw == before
    assert [candidate.doi for candidate in result] == [item["DOI"] for item in items]
    assert result[position].title == items[position]["project"][0]["project-title"][0]["title"]
    assert result[position].record_type == "grant"
    assert result[position].authors == () and result[position].abstract == ""
    assert result[position].pdf_url is None and result[position].license is None
    # Project funding/investigator metadata is not fabricated as publication
    # authorship, and a landing page is not promoted to a fulltext PDF.
    for index, candidate in enumerate(result):
        if index != position:
            assert candidate == normalize_search("crossref", {"message": {"items": [items[index]]}})[0]
            assert candidate.record_type == "journal-article"
            assert candidate.title == items[index]["title"][0]


def test_raw_top_level_title_has_precedence_and_record_category_is_not_guessed():
    item = {**grant(), "title": ["Deposited grant-level title"]}
    result = normalize_search("crossref", {"message": {"items": [item]}})[0]
    assert result.title == "Deposited grant-level title" and result.record_type == "grant"
    old_record = {"provider": "crossref", "record_id": "10.1234/old", "doi": "10.1234/old", "title": "Legacy source"}
    assert SourceCandidate.model_validate(old_record).record_type is None
    legacy = {"DOI": "10.1234/old", "title": ["Legacy source"]}
    assert normalize_search("crossref", {"message": {"items": [legacy]}})[0].record_type is None
    for category in ("proceedings-article", "book-chapter", "posted-content", "dataset"):
        assert normalize_search("crossref", {"message": {"items": [{**article(0), "type": category}]}})[0].record_type == category


def test_identical_project_titles_do_not_duplicate_one_grant_or_merge_other_dois():
    item = grant()
    item["project"].append(deepcopy(item["project"][0]))
    distinct_grant = {**deepcopy(item), "DOI": "10.1234/grant-b"}
    candidates = normalize_search("crossref", {"message": {"items": [item, distinct_grant]}})
    assert len(candidates) == 2 and candidates[0].title == candidates[1].title
    assert candidates[0].record_id != candidates[1].record_id


@pytest.mark.parametrize("replacement,field", [
    ({"project": []}, "project"),
    ({"project": [{}]}, "project[0].project-title"),
    ({"project": [{"project-title": []}]}, "project[0].project-title"),
    ({"project": [{"project-title": [{"title": ""}]}]}, "project[0].project-title[0].title"),
    ({"project": [{"project-title": [{"title": {"not": "text"}}]}]}, "project[0].project-title[0].title"),
    ({"project": [{"project-title": [{"title": "First project"}]}, {"project-title": [{"title": "Second project"}]}]}, "multiple distinct titles"),
    ({"project": [{"project-title": [{"title": "English title"}, {"title": "Different language title"}]}]}, "multiple distinct titles"),
    ({"title": "not an array"}, "title"),
])
def test_invalid_or_ambiguous_metadata_has_an_indexed_error_and_no_partial_result(replacement, field):
    items = [article(0), {**grant(), **replacement}, article(2)]
    raw = {"message": {"items": items}}
    before = deepcopy(raw)
    with pytest.raises(FrameworkError) as failure:
        normalize_search("crossref", raw)
    assert failure.value.code == "search_invalid"
    assert "message.items[1]" in str(failure.value) and field in str(failure.value)
    assert raw == before


def test_non_grant_cannot_borrow_project_title_to_invent_a_publication_title():
    raw = {"message": {"items": [{**grant(), "type": "journal-article"}]}}
    with pytest.raises(FrameworkError, match="title is missing"):
        normalize_search("crossref", raw)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_real_service_and_storage_preserve_grant_or_verified_error_detail(tmp_path, monkeypatch, ambiguous):
    repo = repository(tmp_path)
    task = authorize_task(repo, "crossref-worker")
    entry = grant()
    if ambiguous:
        entry["project"].append({"project-title": [{"title": "Another distinct funded project"}]})
    raw = {"status": "ok", "message": {"items": [article(0), entry, article(2)]}}
    raw_bytes = json.dumps(raw).encode()
    requests, client = [], httpx.AsyncClient
    def handler(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(raw_bytes))
    monkeypatch.setattr(live_literature.httpx, "AsyncClient", lambda **kwargs: client(
        **{**kwargs, "transport": httpx.MockTransport(handler)}))
    calls = AsyncCalls(repo)
    service = LiteratureService(repo, calls, LiveLiteratureTransport(repo.live_config().retrieval), FixtureParser({}))
    result = asyncio.run(service.search(task, "crossref-query", "crossref", "Public research topic"))
    saved = calls.ledger.row("crossref-query")["response"]
    assert saved["payload"]["raw"] == raw and saved["raw_http"][0]["status_code"] == 200
    assert repo.inspect("search")[0] == result
    if ambiguous:
        assert result["status"] == "failed" and result["candidates"] == [] and result["error"] == "search_invalid"
        assert "message.items[1].project" in result["error_detail"]
        assert "multiple distinct titles" in result["error_detail"]
        assert result["error_detail"] == saved["payload"]["diagnostic_detail"]
    else:
        assert result["status"] == "ok" and len(result["candidates"]) == 3
        assert result["candidates"][1]["record_type"] == "grant"
        assert "error_detail" not in result and "diagnostic_detail" not in saved["payload"]
    assert asyncio.run(service.search(task, "crossref-query", "crossref", "Public research topic")) == result
    assert len(requests) == 1 and calls.ledger.row("crossref-query")["send_count"] == 1


@pytest.mark.parametrize("raw_valid", [False, True])
def test_diagnostic_detail_cannot_be_invented_independently_of_saved_provider_body(tmp_path, raw_valid):
    repo = repository(tmp_path)
    task = authorize_task(repo, "crossref-worker")
    invalid = {**grant(), "project": []}
    raw = {"message": {"items": [grant() if raw_valid else invalid]}}
    class SavedFixture:
        sends = 0
        async def search(self, provider, query):
            self.sends += 1
            return {"payload": {"provider": provider, "query": query, "raw": raw,
                "diagnostic": "search_invalid", "diagnostic_detail": "Invented diagnostic"}, "cost_microusd": 0}
    transport, calls = SavedFixture(), AsyncCalls(repo)
    service = LiteratureService(repo, calls, transport, FixtureParser({}))
    with pytest.raises(FrameworkError) as failure:
        asyncio.run(service.search(task, "unbound-detail", "crossref", "Public topic"))
    assert failure.value.code == "unbound_response" and not repo.inspect("search")
    assert calls.ledger.row("unbound-detail")["response"]["payload"]["raw"] == raw and transport.sends == 1


def test_old_explicit_failure_is_not_silently_upgraded_by_a_new_normalizer(tmp_path):
    repo = repository(tmp_path)
    task = authorize_task(repo, "crossref-worker")
    raw = {"message": {"items": [article(0), grant()]}}
    class PriorFailure:
        async def search(self, provider, query):
            return {"payload": {"provider": provider, "query": query, "raw": raw,
                "diagnostic": "search_invalid", "authorized_candidates": []}, "cost_microusd": 0}
    calls = AsyncCalls(repo)
    service = LiteratureService(repo, calls, PriorFailure(), FixtureParser({}))
    result = asyncio.run(service.search(task, "prior-failure", "crossref", "Public topic"))
    assert len(normalize_search("crossref", raw)) == 2
    assert result["status"] == "failed" and result["error"] == "search_invalid" and result["candidates"] == []
    assert "error_detail" not in result
