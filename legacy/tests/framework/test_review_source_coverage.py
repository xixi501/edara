"""Per-item review declarations must cover cited sources already read by the reviewer."""
import asyncio
from copy import deepcopy
import json

import aiosqlite
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import AtomDraft, ParsedDocument, ParsedSpan, RelationDraft, ScienceDraft, StatementDraft
from edara.framework.runtime.science import execute_science_worker
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from test_science_storage import setup_science, authorize, add_document, finish, parsed


def review_fixture(tmp_path):
    repo = setup_science(tmp_path)
    parts = ["A mechanism relies on condition C.", "The paper reports a bounded effect.",
             "Condition C has only been measured in the original setting.", "An unrelated author work note."]
    text, start, spans = "\n\n".join(parts), 0, []
    for index, part in enumerate(parts):
        spans.append(ParsedSpan(key=f"p{index}", page=index + 1, start=start, end=start + len(part), origin="fixture",
            context_keys=("p3",) if index == 2 else ()))
        start += len(part) + 2
    document = ParsedDocument(parser=parsed().parser, text=text, structure={"fixture": "review-coverage"}, spans=tuple(spans))
    acquire = authorize(repo, "acquire")
    _, saved, _, _ = add_document(repo, acquire, parse=document)
    finish(repo, acquire)
    author = authorize(repo, "extract")
    for span in saved.spans:
        repo.read_span(author, span.span_id)
    draft = ScienceDraft(kind="extract", text="Separate mechanism, report and relationship.",
        atoms=(AtomDraft(key="mechanism", mechanism=parts[0], conditions=(parts[2],), effect="A conditional mechanism",
            span_ids=(saved.spans[0].span_id, saved.spans[2].span_id)),),
        statements=(StatementDraft(key="report", statement=parts[1], conditions=("Condition C",), span_ids=(saved.spans[1].span_id,)),),
        relations=(RelationDraft(key="relation", atom_key="mechanism", statement_key="report", relation="supports",
            reason="The claimed support needs independent scrutiny of the source conditions."),))
    finish(repo, author, draft)
    reviewer = authorize(repo, "review")
    return repo, reviewer, saved


class CoverageReviewer(BaseChatModel):
    omit_relation_condition: bool = False

    @property
    def _llm_type(self):
        return "review-coverage-offline-fixture"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        raise AssertionError("async only")

    async def _agenerate(self, messages, **kwargs):
        contexts = []
        for message in messages:
            try:
                value = json.loads(message.content)
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict) and value.get("kind") == "task_package":
                contexts.append(value)
        context = contexts[0]
        assigned = set(context["package"]["review_artifact_ids"])
        records = [record for record in context["artifacts"] if record["artifact_id"] in assigned]
        delivered = {span["ref"]["span_id"] for span in context["mandatory_spans"]}
        assert all(set(record["required_source_span_ids"]) <= delivered for record in records)
        tool_results = [message for message in messages if isinstance(message, ToolMessage) and message.name == "artifacts"]
        if not tool_results:
            call = {"id": "coverage-artifacts", "name": "artifacts", "args": {}}
        else:
            from_tool = {record["artifact_id"]: record for record in json.loads(tool_results[-1].content)}
            reviews = []
            for record in records:
                assert record["required_source_span_ids"] == from_tool[record["artifact_id"]]["required_source_span_ids"]
                required = record["required_source_span_ids"]
                citations = [identity for identity in required if not identity.endswith(":p2")] if (
                    self.omit_relation_condition and record["kind"] == "relation") else required
                reviews.append({"artifact_id": record["artifact_id"], "span_ids": citations,
                    "verdict": "insufficient" if record["kind"] == "relation" else "accepted",
                    "reason": "The bounded report does not establish the proposed mechanism." if record["kind"] == "relation"
                              else "The assigned object faithfully retains the cited source qualification."})
            call = {"id": "coverage-final", "name": "ScienceDraft", "args": {"kind": "review",
                "text": "Independent judgments retain the unresolved relationship.", "reviews": reviews,
                # Even a complete top-level list cannot replace item-level coverage.
                "span_ids": sorted(delivered)}}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call],
            response_metadata={"simulation_cost_microusd": 20}))])


def execute(repo, task, calls):
    async def run():
        async with aiosqlite.connect(repo.root / "checkpoints.sqlite") as connection:
            return await execute_science_worker(task, repo, calls, AsyncSqliteSaver(connection))
    return asyncio.run(run())


def test_review_view_is_derived_without_reads_or_scientific_mutation(tmp_path):
    repo, reviewer, document = review_fixture(tmp_path)
    with repo.workspace.connection() as db:
        before = [tuple(row) for row in db.execute("SELECT artifact_id,data FROM science_artifacts WHERE run_id=? ORDER BY artifact_id", (repo.run_id,))]
    assert repo.science_reads(reviewer.task_id) == ()
    views = repo.artifacts(reviewer)
    assert repo.science_reads(reviewer.task_id) == ()
    relation = next(record for record in views if record["kind"] == "relation")
    expected = {span.span_id for span in document.spans[:3]}
    assert set(relation["required_source_span_ids"]) == expected
    assert {read["span_id"] for read in relation["dependencies"]} == {span.span_id for span in document.spans}
    assert document.spans[3].span_id not in relation["required_source_span_ids"]
    context = ContextBuilder(repo).build(reviewer)
    assert {span["ref"]["span_id"] for span in context["mandatory_spans"]} == {read.span_id for read in repo.science_reads(reviewer.task_id)}
    with repo.workspace.connection() as db:
        assert [tuple(row) for row in db.execute("SELECT artifact_id,data FROM science_artifacts WHERE run_id=? ORDER BY artifact_id", (repo.run_id,))] == before
    assert all("required_source_span_ids" not in record for record in repo.inspect("artifact"))


def test_required_coverage_is_exposed_only_for_assigned_review_targets(tmp_path, monkeypatch):
    repo, reviewer, _ = review_fixture(tmp_path)
    original = repo._package
    package = repo.package(reviewer)
    assigned = package.review_artifact_ids[:1]
    # Exercise the read-only projection with a narrower authorized review view;
    # the stored package and scientific records are left untouched.
    monkeypatch.setattr(repo, "_package", lambda db, task: original(db, task).model_copy(update={"review_artifact_ids": assigned}))
    records = repo.artifacts(reviewer)
    assert {record["artifact_id"] for record in records if "required_source_span_ids" in record} == set(assigned)
    assert repo.science_reads(reviewer.task_id) == ()


@pytest.mark.parametrize("omit", [True, False])
def test_actual_requests_carry_each_required_set_but_gate_still_checks_each_declaration(tmp_path, monkeypatch, omit):
    repo, reviewer, document = review_fixture(tmp_path)
    from edara.framework.providers import model_factory
    factory = model_factory.backend_for
    monkeypatch.setattr(model_factory, "backend_for", lambda repo, task, purpose=None:
        factory(repo, task, purpose=purpose) if purpose else CoverageReviewer(omit_relation_condition=omit))
    calls = AsyncCalls(repo)
    result = execute(repo, reviewer, calls)
    assert {read.span_id for read in result.read_set} == {span.span_id for span in document.spans}
    rows = [row for row in calls.rows() if row["task_id"] == reviewer.task_id]
    assert len(rows) == 2 and all(row["send_count"] == 1 for row in rows)
    for row in rows:
        context = next(json.loads(message["data"]["content"]) for message in row["request"]["messages"]
            if message["type"] == "human" and message["data"]["content"].startswith('{"artifacts":'))
        assert all("required_source_span_ids" in record for record in context["artifacts"])
        assert all(set(record["required_source_span_ids"]) <= {read.span_id for read in result.read_set} for record in context["artifacts"])
        assert "each item's declared coverage" in row["request"]["messages"][0]["data"]["content"]
    relation = next(record for record in repo.artifacts(reviewer) if record["kind"] == "relation")
    item = next(review for review in result.draft.reviews if review.artifact_id == relation["artifact_id"])
    assert item.verdict == "insufficient"  # The coverage view never approves an object.
    before_draft = deepcopy(result.draft)
    if omit:
        assert set(relation["required_source_span_ids"]) - set(item.span_ids) == {document.spans[2].span_id}
        with pytest.raises(FrameworkError) as failure:
            repo.submit(reviewer, result)
        assert failure.value.code == "review_source_declaration"
        assert document.spans[2].span_id in str(failure.value)
        assert not repo.inspect("review") and repo.receipt(reviewer.task_id) is None
    else:
        assert repo.submit(reviewer, result).status == "recorded"
        reviewed = next(record for record in repo.inspect("review") if record["artifact_id"] == relation["artifact_id"])
        assert reviewed["verdict"] == "insufficient" and reviewed["reason"] == item.reason
        assert any(gap["status"] == "open" and relation["artifact_id"] in gap["affected_ids"] for gap in repo.inspect("gap"))
    assert result.draft == before_draft


def test_saved_review_response_recovery_preserves_coverage_verdicts_and_fees(tmp_path, monkeypatch):
    repo, reviewer, _ = review_fixture(tmp_path)
    from edara.framework.providers import model_factory
    factory = model_factory.backend_for
    monkeypatch.setattr(model_factory, "backend_for", lambda repo, task, purpose=None:
        factory(repo, task, purpose=purpose) if purpose else CoverageReviewer())
    def fault(boundary, operation):
        if boundary == "after_response_saved" and operation == reviewer.task_id + "/worker/1":
            raise RuntimeError("final review response saved")
    calls = AsyncCalls(repo, fault=fault)
    with pytest.raises(RuntimeError, match="response saved"):
        execute(repo, reviewer, calls)
    before = calls.rows()
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    reviewer, calls = reopened.task(reviewer.task_id), AsyncCalls(reopened)
    result = execute(reopened, reviewer, calls)
    assert len(calls.rows()) == len(before)
    receipt = reopened.submit(reviewer, result)
    assert receipt.status == "recorded"
    stable = calls.rows()
    assert execute(reopened, reviewer, calls) == result and reopened.submit(reviewer, result) == receipt
    assert calls.rows() == stable
    assert all(row["send_count"] == 1 for row in stable)
    assert any(review["verdict"] == "insufficient" for review in reopened.inspect("review"))
