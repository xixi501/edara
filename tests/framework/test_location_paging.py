"""Bounded metadata tools preserve complete documents and actual source reads."""
from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
import pytest

from edara.framework.context import ContextBuilder, check_capacity
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from edara.framework.domain.science_output import draft_schema
from edara.framework.literature import FixtureParser, LiteratureService
from edara.framework.literature.directory import document_metadata
from edara.framework.providers.decisions import Selector
from edara.framework.providers.science_fake import ScienceFakeModel
from edara.framework.runtime.science import LocateInput, authorize as authorize_tool
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.blobs import canonical

from test_science_storage import setup_science, authorize, add_document, candidate
from test_literature_service import authorize as service_run


def parsed_positions(count, label="fixture"):
    text, spans = "", []
    for index in range(count):
        body = f"{label} position {index}: explicit source condition and bounded observation."
        start = len(text)
        text += body + "\n"
        spans.append(ParsedSpan(key=f"{label}/texts/{index}", page=1 + index // 27,
            kind="table" if index % 17 == 0 else "text", start=start, end=start + len(body),
            bbox=(31.125, 42.5, 512.75, 69.625), origin="mixed", uncertain=index % 29 == 0,
            cells=({"row": 0, "column": 0, "text": "PRIVATE_TABLE_BODY"},) if index % 17 == 0 else (),
            context_keys=(f"{label}/texts/{index - 1}",) if index else ()))
    return ParsedDocument(parser=ParserIdentity(name="fixture", version="location-pages/v1", config={}, resources_sha256="a" * 64),
        text=text, structure={"fixture": "complete synthetic positions"}, spans=tuple(spans))


def large_repository(tmp_path):
    repo = setup_science(tmp_path)
    with repo.workspace.transaction() as db:
        data = json.loads(repo._question(db, "method")["data"])
        data.update(max_sources=10, max_searches=10)
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(data), repo.run_id))
    task = authorize(repo, "acquire")
    for index, count in enumerate((342, 248, 1104, 510, 537)):
        add_document(repo, task, item=candidate(f"paper-{index}"), label=f"paper-{index}",
                     parse=parsed_positions(count, f"paper-{index}"))
    return repo, task


def test_2741_position_pages_are_bounded_exhaustive_and_do_not_claim_source_reading(tmp_path):
    async def exercise():
        repo, task = large_repository(tmp_path)
        calls = AsyncCalls(repo)
        service = LiteratureService(repo, calls, None, None, selector=Selector("lexical"))
        documents = repo.documents(task)
        originals = [d.model_dump(mode="json") for d in documents]
        catalogue = {"sources": repo.catalog(task), "documents": [document_metadata(d) for d in documents]}
        assert sum(d["span_count"] for d in catalogue["documents"]) == 2741
        assert all("spans" not in d for d in catalogue["documents"])
        assert len(canonical(catalogue)) < 15000 and "PRIVATE_TABLE_BODY" not in json.dumps(catalogue)
        context = ContextBuilder(repo).build(task)
        schemas = [{"type": "function", "function": {"name": "locate", "parameters": LocateInput.model_json_schema()}},
                   {"type": "function", "function": {"name": "ScienceDraft", "parameters": draft_schema("extract", material_coverage=True)}}]
        before_calls = calls.rows()
        found, offset, page_sizes = [], 0, []
        while True:
            page = await service.locate(task, "condition", offset=offset, limit=32)
            page_sizes.append(len(canonical(page)))
            assert page["total"] == 2741 and page["offset"] == offset and len(page["spans"]) <= 32
            assert all("text" not in item and "cells" not in item for item in page["spans"])
            messages = [HumanMessage(content=canonical(context).decode()),
                HumanMessage(content="Use the bounded directory; source text still requires read_span."),
                AIMessage(content="", tool_calls=[{"name": "catalog", "args": {}, "id": "catalog"}]),
                ToolMessage(content=canonical(catalogue).decode(), tool_call_id="catalog"),
                AIMessage(content="", tool_calls=[{"name": "locate", "args": {"query": "condition", "offset": offset, "limit": 32}, "id": "locations"}]),
                ToolMessage(content=canonical(page).decode(), tool_call_id="locations")]
            assert check_capacity(messages, schemas, 864832) < 64000
            found.extend(item["span_id"] for item in page["spans"])
            if not page["has_more"]:
                assert page["next_offset"] is None
                break
            assert page["next_offset"] == offset + len(page["spans"])
            offset = page["next_offset"]
        expected = {span.span_id for doc in documents for span in doc.spans}
        assert len(found) == len(set(found)) == len(expected) == 2741 and set(found) == expected
        assert max(page_sizes) < 24000
        assert repo.science_reads(task.task_id) == () and calls.rows() == before_calls
        assert [d.model_dump(mode="json") for d in repo.documents(task)] == originals
        one = await service.locate(task, "", document_id=documents[0].document_id, limit=32)
        assert one["total"] == len(documents[0].spans)
        assert all(item["document_id"] == documents[0].document_id for item in one["spans"])
        beyond = await service.locate(task, "", offset=3000)
        assert beyond["spans"] == [] and beyond["total"] == 2741 and not beyond["has_more"]
        assert service.read_span(task, found[-1])["text"]
        assert {r.span_id for r in repo.science_reads(task.task_id)} <= expected
        assert repo.science_reads(task.task_id) and calls.rows() == before_calls
    asyncio.run(exercise())


def test_large_acquire_returns_summary_with_complete_saved_parse(tmp_path):
    async def exercise():
        repo, task, calls, transport, _ = await service_run(tmp_path)
        raw = next(iter(transport.documents.values()))
        parser = FixtureParser({raw: parsed_positions(2741)})
        service = LiteratureService(repo, calls, transport, parser, selector=Selector("lexical"))
        result = await service.search(task, task.task_id + "/search", "crossref", repo.package(task).query_terms[0])
        acquired = await service.acquire(task, task.task_id + "/fetch", result["search_id"], 0)
        assert acquired["status"] == "parsed" and acquired["span_count"] == 2741
        assert acquired["location_tool"] == "locate" and "spans" not in acquired
        assert "spans" not in acquired["document"] and len(canonical(acquired)) < 5000
        assert len(repo.documents(task)[0].spans) == 2741
        assert "PRIVATE_TABLE_BODY" in json.dumps(repo.documents(task)[0].model_dump(mode="json"))
        assert repo.science_reads(task.task_id) == ()
        assert transport.search_count == transport.fetch_count == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("arguments", [{"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 33},
                                      {"document_id": "foreign-document"}])
def test_location_scope_and_page_limits_are_rejected_before_tool_side_effects(tmp_path, arguments):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    with pytest.raises(FrameworkError):
        authorize_tool(task, repo, "locate", {"query": "", **arguments})
    assert repo.science_reads(task.task_id) == ()
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND name='locate'", (repo.run_id,)).fetchone()[0] == 0


def test_fake_follows_the_returned_page_offset_from_actual_tool_history():
    package = {"kind": "task_package", "package": {}, "mandatory_spans": [
        {"ref": {"span_id": "first"}, "text": "Method M satisfies condition C."}]}
    page = {"spans": [{"span_id": "first"}], "total": 2, "offset": 0, "limit": 1,
            "has_more": True, "next_offset": 1, "query": "condition", "document_id": "doc"}
    messages = [HumanMessage(content=json.dumps({"kind": "science_worker", "work_kind": "extract"})),
        HumanMessage(content=json.dumps(package)), ToolMessage(content=json.dumps(page), name="locate", tool_call_id="page"),
        ToolMessage(content=json.dumps({"ref": {"span_id": "first"}, "text": "Method M satisfies condition C."}), name="read_span", tool_call_id="read")]
    name, args = ScienceFakeModel._science_worker(messages)
    assert name == "locate" and args == {"query": "condition", "document_id": "doc", "offset": 1, "limit": 1}
