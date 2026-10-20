"""Independent design reviewers can discover authorized source positions."""
from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, messages_to_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import SourceScreening
from edara.framework.domain.science import ScienceDraft, ScienceResult
from edara.framework.literature.service import LiteratureService
from edara.framework.profiles.literature import service
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible, _outputs, _readings
from edara.framework.runtime.proposal import execute_proposal_worker, validate_batch

from test_scoped_material_coverage import pending_scoped_supplement, new_source, recheck_task
from test_science_storage import authorize, add_document, saved


def excluded_source_review(tmp_path, monkeypatch):
    repo, calls, grant, candidate, _, _ = pending_scoped_supplement(tmp_path, monkeypatch)
    source, document = new_source(repo, grant, "reviewer-may-inspect")
    context = ContextBuilder(repo).build(grant)
    draft = ScienceDraft(kind="acquire", text="The author excluded this report by catalogue inspection only.",
        source_screenings=(SourceScreening(source_id=source.source_id, judgment="excluded", basis="catalog",
            reason="The author regards the report as outside the candidate intervention."),))
    call = saved(repo, grant, "author-screening", draft,
        request={"messages": messages_to_dict([HumanMessage(content=json.dumps(context))])})
    repo.submit(grant, ScienceResult(draft=draft, read_set=repo.science_reads(grant.task_id), call_ids=(call,)))
    task = recheck_task(repo, candidate)
    return repo, calls, task, grant, source, document


def test_reviewer_locates_excluded_source_then_reads_it_through_recorded_tools(tmp_path, monkeypatch):
    repo, calls, task, _, source, document = excluded_source_review(tmp_path, monkeypatch)
    package = repo.package(task)
    assert "locate" in task.allowed_capabilities
    assert "search" not in task.allowed_capabilities and "acquire" not in task.allowed_capabilities
    assert document.document_id in package.document_ids
    assert not {span.span_id for span in document.spans}.intersection(package.required_span_ids)
    original = ProposalFakeModel._science_worker

    def review_from_visible_messages(messages):
        prompt, context, tools = visible(messages)
        if prompt.get("work_kind") == "check_candidate":
            excluded = [item for item in context["package"]["material_coverage"]["sources"]
                if (item.get("screening") or {}).get("judgment") == "excluded" and item.get("document_id")]
            if excluded:
                identity = excluded[0]["document_id"]
                pages = [page for page in _outputs(tools, "locate") if page.get("document_id") == identity]
                if not pages:
                    # Omit query deliberately: the public schema and coroutine
                    # must both support document-only enumeration.
                    return "locate", {"document_id": identity, "limit": 1}
                page = pages[-1]
                readings = _readings(context, tools)
                for item in page["spans"]:
                    if item["span_id"] not in readings:
                        return "read_span", {"span_id": item["span_id"]}
                if page["has_more"]:
                    return "locate", {"document_id": identity, "offset": page["next_offset"], "limit": 1}
        return original(messages)

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(review_from_visible_messages))
    original_locate = LiteratureService.locate
    pages = []

    async def inspect_directory(literature, assigned, *args, **kwargs):
        before = repo.science_reads(assigned.task_id)
        page = await original_locate(literature, assigned, *args, **kwargs)
        assert repo.science_reads(assigned.task_id) == before
        assert all("text" not in item and "cells" not in item for item in page["spans"])
        pages.append(page)
        return page

    monkeypatch.setattr(LiteratureService, "locate", inspect_directory)
    before = calls.rows()

    async def exercise():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "proposal-locate-checkpoints.sqlite")) as saver:
            result = await execute_proposal_worker(task, repo, calls, saver)
            completed = calls.rows()
            assert await execute_proposal_worker(task, repo, calls, saver) == result
            assert calls.rows() == completed
            return result

    result = asyncio.run(exercise())
    assert pages and {page["document_id"] for page in pages} == {document.document_id}
    assert pages[0]["query"] == "" and pages[0]["offset"] == 0
    assert len(pages) == 3 and not pages[-1]["has_more"]
    assert {r.document_id for r in result.read_set} >= {document.document_id}
    reading = next(r for r in result.read_set if r.document_id == document.document_id)
    assert reading.span_id in {span.span_id for span in document.spans}
    screening = next(item for item in result.draft.assessment.material_coverage.sources if item.source_id == source.source_id)
    assert screening.judgment == "relevant" and screening.span_ids
    assert set(screening.span_ids) <= {r.span_id for r in result.read_set if r.document_id == document.document_id}
    assert all(row["kind"] not in {"search", "fetch"} for row in calls.rows()[len(before):])
    with repo.workspace.connection() as db:
        names = [row[0] for row in db.execute("SELECT name FROM tools WHERE run_id=? AND task_id=? ORDER BY rowid", (repo.run_id, task.task_id))]
    assert names.count("locate") == 3 and "read_span" in names
    assert repo.receipt(task.task_id) is None  # Reading and a draft do not approve the candidate.


def test_locate_scope_and_ungranted_search_fail_before_any_tool_receipt(tmp_path, monkeypatch):
    repo, calls, task, grant, _, _ = excluded_source_review(tmp_path, monkeypatch)
    _, later = new_source(repo, grant, "not-in-frozen-review-package")
    other = repo.workspace.create_run("literature_supported", "coverage")
    other_task = authorize(other, "acquire")
    _, foreign, _, _ = add_document(other, other_task)
    before = repo.science_reads(task.task_id)
    denied = [("locate", {"document_id": later.document_id}),
        ("locate", {"document_id": foreign.document_id}),
        ("locate", {"limit": 33}), ("locate", {"offset": -1}),
        ("search", {"provider": "arxiv", "query": "ungranted query"}),
        ("acquire", {"search_id": "ungranted-search", "candidate_index": 0})]
    for index, (name, arguments) in enumerate(denied):
        with pytest.raises(FrameworkError):
            validate_batch(AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": f"denied-{index}"}]), task, repo)
    assert repo.science_reads(task.task_id) == before
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0] == 0
    literature = service(repo, calls)
    with pytest.raises(FrameworkError, match="outside"):
        asyncio.run(literature.locate(task, document_id=foreign.document_id))
    assert repo.science_reads(task.task_id) == before
