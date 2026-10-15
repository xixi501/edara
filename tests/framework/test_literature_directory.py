"""Directories reveal positions; complete table evidence requires a recorded read."""
import asyncio
import json

import aiosqlite
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import AtomDraft, ParsedDocument, ParsedSpan, ParserIdentity, ScienceDraft, ScienceResult
from edara.framework.literature import FixtureParser, LiteratureService
from edara.framework.literature.directory import document_metadata, span_metadata
from edara.framework.providers.decisions import FixtureDecisionsTransport, Selector, lexical_score
from edara.framework.runtime.science import execute_science_worker
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from test_literature_service import authorize as authorize_service
from test_science_storage import authorize, finish, saved


BODY, CELL, CAPTION, NOTE = "TABLE_BODY_SENTINEL", "CELL_ONLY_SENTINEL", "CAPTION_SENTINEL", "FOOTNOTE_SENTINEL"


def table_fixture():
    parts = [CAPTION, BODY + " | Header | 7.25", NOTE]
    text = "\n\n".join(parts)
    spans, start = [], 0
    cells = ({"row": 0, "column": 0, "text": CELL, "column_header": True},
             {"row": 1, "column": 0, "text": "7.25", "bbox": [1, 2, 3, 4]})
    for key, kind, part in zip(("caption", "table", "note"), ("caption", "table", "footnote"), parts):
        spans.append(ParsedSpan(key=key, kind=kind, page=2, end_page=3 if kind == "table" else None,
            start=start, end=start + len(part), bbox=(1, 2, 30, 40), origin="mixed", uncertain=True,
            cells=cells if kind == "table" else (), context_keys=("caption", "note") if kind == "table" else ()))
        start += len(part) + 2
    return ParsedDocument(parser=ParserIdentity(name="fixture", version="table-directory/v1", config={}, resources_sha256="b" * 64),
        text=text, structure={"fixture": True, "complete_table_cells": cells}, spans=tuple(spans))


async def environment(tmp_path, name="literature_supported"):
    repo, task, calls, transport, _ = await authorize_service(tmp_path, name)
    raw = next(iter(transport.documents.values()))
    parser = FixtureParser({raw: table_fixture()})
    selector = Selector("jev", calls, FixtureDecisionsTransport()) if name == "literature_jev" else Selector("lexical", calls)
    service = LiteratureService(repo, calls, transport, parser, selector=selector)
    return repo, task, calls, transport, parser, service, raw


class DirectoryProbeModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "directory-projection-offline-fixture"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        raise AssertionError("async only")

    async def _agenerate(self, messages, **kwargs):
        results = [message for message in messages if isinstance(message, ToolMessage)]
        inputs = "\n".join(message.content for message in messages)
        read = next((message for message in results if message.name == "read_span"), None)
        if read is None:
            assert all(sentinel not in inputs for sentinel in (BODY, CELL, CAPTION, NOTE))
        else:
            assert all(sentinel in inputs for sentinel in (BODY, CELL, CAPTION, NOTE))
        contexts = []
        for message in messages:
            try:
                value = json.loads(message.content)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get("kind") == "task_package":
                contexts.append(value["package"])
        grant = contexts[0]
        previous = results[-1] if results else None
        content = json.loads(previous.content) if previous is not None else None
        if previous is None:
            name, arguments = "search", {"provider": grant["allowed_providers"][0], "query": grant["query_terms"][0]}
        elif previous.name == "search":
            assert content["candidates"]
            name, arguments = "acquire", {"search_id": content["search_id"], "candidate_index": 0}
        elif previous.name == "acquire":
            assert content["status"] == "parsed"
            name, arguments = "catalog", {}
        elif previous.name == "catalog":
            assert content["documents"]
            name, arguments = "locate", {"query": ""}
        elif previous.name == "locate":
            selected = next(span for span in content["spans"] if span["kind"] == "table")
            assert "cells" not in selected
            name, arguments = "read_span", {"span_id": selected["span_id"]}
        else:
            assert previous.name == "read_span"
            name, arguments = "ScienceDraft", {"kind": "acquire", "text": "Read the source table and its local context; review remains pending.",
                "span_ids": [content["ref"]["span_id"]]}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
            "id": f"directory-step-{len(results)}", "name": name, "args": arguments}],
            response_metadata={"simulation_cost_microusd": 20}))])


async def worker(repo, task, calls):
    async with aiosqlite.connect(repo.root / "checkpoints.sqlite") as connection:
        saver = AsyncSqliteSaver(connection)
        return await execute_science_worker(task, repo, calls, saver)


@pytest.mark.parametrize("crash", [False, True])
def test_actual_agent_sees_table_only_after_read_and_recovers_without_repeating_tools(tmp_path, monkeypatch, crash):
    async def run():
        repo, task, calls, transport, parser, _, raw = await environment(tmp_path)
        from edara.framework.providers import model_factory
        factory = model_factory.backend_for
        monkeypatch.setattr(model_factory, "backend_for", lambda repo, task, purpose=None:
            factory(repo, task, purpose=purpose) if purpose else DirectoryProbeModel())
        monkeypatch.setattr("edara.framework.profiles.literature.service", lambda repo, calls:
            LiteratureService(repo, calls, transport, parser, Selector("lexical", calls)))
        if crash:
            def fault(boundary, identity):
                if boundary == "after_response_saved" and identity == task.task_id + "/worker/4":
                    raise RuntimeError("read response saved before tool dispatch")
            calls.fault = fault
            with pytest.raises(RuntimeError, match="before tool dispatch"):
                await worker(repo, task, calls)
            assert repo.science_reads(task.task_id) == ()
            repo = Workspace(repo.workspace.root).run(repo.run_id)
            task, calls = repo.task(task.task_id), AsyncCalls(repo)
        result = await worker(repo, task, calls)
        models = [row for row in calls.rows() if row["task_id"] == task.task_id and row["kind"] == "model"]
        assert len(models) == 6
        locate_schema = next(t["function"]["parameters"] for t in models[0]["request"]["tools"] if t["function"]["name"] == "locate")
        assert locate_schema["properties"]["limit"]["maximum"] == 32
        assert locate_schema["properties"]["offset"]["minimum"] == 0
        for row in models[:5]:
            request = json.dumps(row["request"], ensure_ascii=False)
            assert all(sentinel not in request for sentinel in (BODY, CELL, CAPTION, NOTE))
        assert all(sentinel in json.dumps(models[-1]["request"], ensure_ascii=False) for sentinel in (BODY, CELL, CAPTION, NOTE))
        document = repo.documents(task)[0]
        table = next(span for span in document.spans if span.kind == "table")
        assert {read.span_id for read in result.read_set} == {span.span_id for span in document.spans}
        reading = repo.read_span(task, table.span_id)
        assert reading["ref"]["cells"] == [dict(cell) for cell in table.cells]
        assert {entry["text"] for entry in reading["context"]} == {CAPTION, NOTE}
        original = document.model_dump(mode="json")
        assert repo.inspect("document", document.document_id) == original
        assert repo.inspect("span", table.span_id)["ref"]["cells"] == original["spans"][1]["cells"]
        assert repo.binary.get(document.raw) == raw and repo.blobs.get(document.text) == table_fixture().text
        assert repo.blobs.get(document.structure)["complete_table_cells"][0]["text"] == CELL
        projected = document_metadata(document)
        assert CELL not in json.dumps(projected) and "spans" not in projected and projected["span_count"] == len(document.spans)
        for span in document.spans:
            assert span_metadata(span) == {key: value for key, value in span.model_dump(mode="json").items() if key != "cells"}
        assert repo.documents(task)[0].model_dump(mode="json") == original
        receipt = repo.submit(task, result)
        assert receipt.status == "recorded"
        before = calls.rows()
        assert await worker(repo, task, calls) == result and repo.submit(task, result) == receipt
        assert calls.rows() == before and all(row["send_count"] == 1 for row in before)
        assert transport.search_count == transport.fetch_count == 1
        with repo.workspace.connection() as db:
            assert [row[0] for row in db.execute("SELECT name FROM tools WHERE task_id=? ORDER BY rowid", (task.task_id,))] == ["search", "acquire", "catalog", "locate", "read_span"]
    asyncio.run(run())


@pytest.mark.parametrize("name", ["literature_supported", "literature_jev"])
def test_selectors_keep_complete_ranking_inputs_but_return_metadata_without_reads(tmp_path, name):
    async def run():
        repo, task, calls, _, _, service, _ = await environment(tmp_path, name)
        query = repo.package(task).query_terms[0]
        search = await service.search(task, task.task_id + "/search", "crossref", query)
        acquired = await service.acquire(task, task.task_id + "/fetch", search["search_id"], 0)
        assert CELL not in json.dumps(acquired) and "spans" not in acquired and acquired["span_count"] == 3
        candidates = repo.selection_candidates(task)
        assert any(BODY in candidate.text for candidate in candidates)
        directory = await service.locate(task, BODY, operation_id=task.task_id + "/locate")
        assert {span["span_id"] for span in directory["spans"]} == {candidate.candidate_id for candidate in candidates}
        assert directory["spans"][0]["kind"] == "table" and repo.science_reads(task.task_id) == ()
        assert all("cells" not in span and "text" not in span for span in directory["spans"])
        if name == "literature_supported":
            assert {span["span_id"]: span["score"] for span in directory["spans"]} == {
                candidate.candidate_id: lexical_score(BODY, candidate.text) for candidate in candidates}
        else:
            operations = [row for row in calls.rows() if row["kind"] == "decisions"]
            assert operations and BODY in json.dumps(operations[0]["request"])
            assert not repo.inspect("review")
        assert await service.locate(task, BODY, operation_id=task.task_id + "/locate") == directory
        assert repo.science_reads(task.task_id) == ()
    asyncio.run(run())


def test_directory_reference_alone_cannot_authorize_an_extraction_submission(tmp_path):
    async def run():
        repo, task, _, _, _, service, _ = await environment(tmp_path)
        search = await service.search(task, task.task_id + "/search", "crossref", repo.package(task).query_terms[0])
        await service.acquire(task, task.task_id + "/fetch", search["search_id"], 0)
        finish(repo, task)
        author = authorize(repo, "extract")
        table = next(span for span in repo.locate(author, "") if span["kind"] == "table")
        assert repo.science_reads(author.task_id) == ()
        draft = ScienceDraft(kind="extract", text="Attempted unreviewed extraction without original reading", atoms=(
            AtomDraft(key="unread", mechanism="A purported table mechanism", conditions=(), effect="A purported effect", span_ids=(table["span_id"],)),))
        operation = saved(repo, author, "unread-final", draft)
        result = ScienceResult(draft=draft, read_set=(), call_ids=(operation,))
        with pytest.raises(FrameworkError) as failure:
            repo.submit(author, result)
        assert failure.value.code == "unread_source"
        assert repo.science_reads(author.task_id) == () and not repo.inspect("artifact")
        assert repo.receipt(author.task_id) is None
    asyncio.run(run())
