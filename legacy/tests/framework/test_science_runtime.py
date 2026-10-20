"""Offline science routes, tool boundaries and context-independent fake logic."""
from __future__ import annotations

import json
import asyncio
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.profiles.literature import SCIENCE_PROFILES, profile
from edara.framework.providers.science_fake import ScienceFakeModel, condition
from edara.framework.runtime.science import validate_batch


def worker_messages(kind, *, text="", tools=(), artifacts=(), uncertain=False):
    return [SystemMessage(content=json.dumps({"kind": "science_worker", "work_kind": kind,
        "role": "reviewer" if kind == "review" else "evidence"})),
        HumanMessage(content=json.dumps({"kind": "task_package", "package": {
            "allowed_providers": ["crossref"], "query_terms": ["method M condition C"]},
            "mandatory_spans": [{"text": text, "ref": {"span_id": "span-a", "uncertain": uncertain}}] if text else [],
            "artifacts": list(artifacts)})), *tools]


def tool(name, result, identity=None):
    return ToolMessage(content=json.dumps(result), name=name, tool_call_id=identity or name)


def test_profiles_supply_visible_text_and_explicit_exact_queries():
    for name in (name for name in SCIENCE_PROFILES if name != "literature_local"):
        settings = profile(name)
        assert settings["query_terms"] == ["method M condition C"]
        assert settings["providers"] == ["crossref"]
        assert "expected" not in settings
    assert "violates condition C" in next(iter(profile("literature_contradicted")["fixtures"]["parsed_documents"].values()))


@pytest.mark.parametrize("text,expected", (
    ("The experiment satisfies condition C. Method M improves the measured score.", "supported"),
    ("The experiment violates condition C. Method M does not improve the measured score.", "contradicted"),
    ("Measurements omit condition C. The report is insufficient.", "unknown"),
))
def test_evidence_comes_from_returned_text(text, expected):
    name, draft = ScienceFakeModel._science_worker(worker_messages("extract", text=text, tools=(
        tool("locate", [{"span_id": "span-a"}]),
        tool("read_span", {"text": text, "ref": {"span_id": "span-a"}}),
    )))
    assert name == "ScienceDraft"
    assert ScienceDraft.model_validate(draft).conclusion == expected
    assert draft["statements"][0]["statement"] == text
    assert condition(text) == expected


def test_worker_uses_new_tool_results_instead_of_call_count():
    messages = worker_messages("acquire")
    assert ScienceFakeModel._science_worker(messages) == ("search", {"provider": "crossref", "query": "method M condition C"})
    messages.append(tool("search", {"search_id": "search-one", "status": "ok", "candidates": [{"title": "M"}]}))
    assert ScienceFakeModel._science_worker(messages) == ("acquire", {"search_id": "search-one", "candidate_index": 0})
    messages[-1] = tool("search", {"search_id": "search-one", "status": "empty", "candidates": []})
    assert ScienceFakeModel._science_worker(messages)[0] == "ScienceDraft"


def test_review_rejects_opposite_relation_and_does_not_accept_uncertain_ocr():
    text = "The experiment violates condition C. Method M does not improve the measured score."
    artifacts = [{"artifact_id": "relation", "kind": "relation", "review_status": "not_reviewed",
                  "data": {"relation": "supports"}}]
    tools = (tool("locate", [{"span_id": "span-a"}]),
             tool("read_span", {"text": text, "ref": {"span_id": "span-a"}}), tool("rank_evidence", []))
    name, draft = ScienceFakeModel._science_worker(worker_messages("review", text=text, artifacts=artifacts, tools=tools))
    assert draft["reviews"][0]["verdict"] == "rejected"
    artifacts[0]["data"]["relation"] = "contradicts"
    _, draft = ScienceFakeModel._science_worker(worker_messages("review", text=text, artifacts=artifacts,
        uncertain=True, tools=(tools[0], tool("read_span", {"text": text, "ref": {"span_id": "span-a", "uncertain": True}}), tools[2])))
    assert draft["reviews"][0]["verdict"] == "insufficient"


def test_summary_receipts_preserve_local_tool_choice():
    messages = worker_messages("acquire")
    messages.append(HumanMessage(content=json.dumps({"kind": "working_memory", "tool_results": [{
        "name": "search", "tool_call_id": "search-result", "content": {
            "search_id": "saved-search", "candidates": [{"title": "M"}], "status": "ok"}}]})))
    assert ScienceFakeModel._science_worker(messages) == ("acquire", {"search_id": "saved-search", "candidate_index": 0})
    messages[-1].content = "Here is a summary of the conversation to date:\n" + json.dumps(
        json.loads(messages[-1].content), separators=(",", ":"))
    assert ScienceFakeModel._science_worker(messages) == ("acquire", {"search_id": "saved-search", "candidate_index": 0})


def test_reviewer_rejects_fabricated_mechanism_even_with_real_citations():
    text = "The experiment satisfies condition C. Method M improves the measured score."
    _, draft = ScienceFakeModel._science_worker(worker_messages("review", text=text,
        artifacts=[{"artifact_id": "atom", "kind": "atom", "review_status": "not_reviewed",
                    "data": {"mechanism": "Method M eliminates all computation."}}], tools=(
            tool("locate", [{"span_id": "span-a"}]),
            tool("read_span", {"text": text, "ref": {"span_id": "span-a"}}), tool("rank_evidence", []))))
    assert draft["reviews"][0]["verdict"] == "rejected"


def test_whole_batch_and_role_rejected_before_tools_can_dispatch():
    task = SimpleNamespace(work_kind="extract", role="evidence")
    response = AIMessage(content="", tool_calls=[
        {"id": "a", "name": "read_span", "args": {"span_id": "source"}},
        {"id": "b", "name": "search", "args": {"provider": "crossref", "query": "x"}},
    ])
    with pytest.raises(FrameworkError, match="exactly one"):
        validate_batch(response, task, None)
    response = AIMessage(content="", tool_calls=[{"id": "a", "name": "ScienceDraft", "args": {
        "kind": "review", "text": "Author tries to approve itself", "reviews": []}}])
    with pytest.raises(FrameworkError, match="authorized role"):
        validate_batch(response, task, None)


def test_policy_reacts_to_records_and_legal_actions():
    observation = {"pending_task_ids": [], "research": [{"target_id": "q", "no_progress": 0,
        "review_pending": ["a"], "unextracted_document_ids": [], "accepted_relations": [],
        "synthesis_current": False, "conclusion": "unknown", "gaps": [{"status": "open"}]}]}
    legal = [{"action": "dispatch", "role": "reviewer", "work_kind": "review", "targets": ["q"]},
             {"action": "stop"}]
    assert ScienceFakeModel._decision({"observation": observation, "legal_actions": legal})["work_kind"] == "review"
    observation["research"][0]["no_progress"] = 2
    assert ScienceFakeModel._decision({"observation": observation, "legal_actions": legal})["action"] == "stop"


def pair_fixture():
    artifacts = [
        {"artifact_id": "atom", "kind": "atom", "data": {"mechanism": "adaptive selection",
            "conditions": ["condition C"], "limitations": ["setting dependent"], "span_ids": ["mechanism-span"]}},
        {"artifact_id": "support", "kind": "statement", "data": {"statement": "measured benefit",
            "conditions": ["condition C"], "limitations": ["small sample"], "span_ids": ["support-span"]}},
        {"artifact_id": "counter", "kind": "statement", "data": {"statement": "measured counterevidence",
            "conditions": ["condition D"], "limitations": ["measurement uncertainty"], "span_ids": ["counter-span"]}},
        {"artifact_id": "relation", "kind": "relation", "data": {
            "relation": "contradicts", "atom_id": "atom", "statement_id": "counter"}},
    ]
    task = SimpleNamespace(task_id="reviewer", run_id="run", allowed_capabilities=("rank_evidence",))
    package = SimpleNamespace(artifact_ids=[a["artifact_id"] for a in artifacts],
                              required_span_ids=[], selector="jev", question="Does adaptive selection help?")
    repo = SimpleNamespace(task=lambda identity: task, package=lambda task: package, artifacts=lambda task: artifacts)

    class Calls:
        def __init__(self):
            self.requests = []

        async def raw(self, operation_id, task, request, send, **kwargs):
            self.requests.append(request)
            return await send()

    return task, repo, package, artifacts, Calls()


def test_rank_evidence_records_complete_pairs_and_keeps_counterevidence():
    from edara.framework.runtime.evidence_selection import rank_evidence
    task, repo, package, artifacts, calls = pair_fixture()
    before = json.dumps(artifacts, sort_keys=True)
    ranked = asyncio.run(rank_evidence(repo, task, calls, "pairs"))
    assert {(pair["atom_id"], pair["statement_id"]) for pair in ranked} == {
        ("atom", "support"), ("atom", "counter")}
    plan = calls.requests[0]["selection_plan"]
    assert len(plan["candidates"]) == 2
    counter = next(candidate for candidate in plan["candidates"]
                   if json.loads(candidate["text"])["statement"]["artifact_id"] == "counter")
    assert counter["required"]
    assert json.loads(counter["text"])["statement"]["limitations"] == ["measurement uncertainty"]
    assert json.dumps(artifacts, sort_keys=True) == before  # Relevance never changes review.


def test_rank_evidence_rejects_unauthorized_objects_before_call():
    from edara.framework.runtime.evidence_selection import rank_evidence
    task, repo, package, artifacts, calls = pair_fixture()
    package.artifact_ids.remove("counter")
    with pytest.raises(FrameworkError, match="unauthorized artifact"):
        asyncio.run(rank_evidence(repo, task, calls, "pairs"))
    assert calls.requests == []


def science_run(tmp_path, name="literature_supported"):
    from edara.framework.domain.workspace import AccountLimits
    from edara.framework.storage.workspace import Workspace
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("science", 100000)
    workspace.configure_account("fake", AccountLimits())
    return workspace.create_run(name, "science")


@pytest.mark.parametrize("name,conclusion", (
    ("literature_supported", "supported"), ("literature_contradicted", "contradicted"),
    ("literature_empty", "unknown"), ("literature_fetch_failure", "unknown"),
    ("literature_insufficient", "unknown"), ("literature_jev", "supported"),
    ("literature_summary", "supported"),
))
def test_science_profiles_reach_different_recorded_routes(tmp_path, name, conclusion):
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.storage.resources import ResourceLedger
    repo = science_run(tmp_path, name)
    calls = AsyncCalls(repo)
    witnessed = []

    async def hooks(boundary, task_id):
        if boundary == "after_science_commit":
            # Acquisition, drafting and even a positive review are not the
            # explicit Policy decision that closes a reviewed gap assessment.
            assert all(gap["status"] == "open" for gap in repo.observe().research[0]["gaps"])
            witnessed.append(repo.task(task_id).work_kind)

    asyncio.run(run(repo, calls, hooks=hooks))
    observation = repo.observe()
    assert observation.stopped
    assert not observation.blocked_task_ids
    assert observation.research[0]["conclusion"] == conclusion
    workers = [task for task in repo.tasks() if task.role != "policy"]
    assert witnessed
    assert workers and all(repo.receipt(task.task_id).status == "recorded" for task in workers)
    if conclusion != "unknown":
        assert any(task.role == "reviewer" for task in workers)
        assert any(task.work_kind == "synthesize" for task in workers)
    if conclusion != "supported":
        assert all(gap["status"] == "open" for gap in observation.research[0]["gaps"])
    before = calls.rows()
    assert before and all(row["send_count"] == 1 for row in before)
    if name == "literature_jev":
        assert any(row["kind"] == "decisions" and row["request"].get("protocol") == "decisions" for row in before)
        paired = [row for row in before if row["kind"] == "decisions" and "evidence-pairs" in row["operation_id"]]
        assert paired
        assert all("atom" in json.loads(candidate["text"]) and "statement" in json.loads(candidate["text"])
                   for row in paired for candidate in row["request"]["request"]["payload"]["state"]["candidates"].values())
    if name == "literature_summary":
        assert any("summary" in row["operation_id"] for row in before)
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before
    summary = ResourceLedger(repo).summary()
    assert summary["spent_microusd"] > 0 and summary["actual_paid_cost_microusd"] == 0


_SCIENCE_CRASH = r'''
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
repo = Workspace(sys.argv[2]).run(sys.argv[3])
boundary, kind = sys.argv[4:6]
async def hook(actual, task_id):
    if actual == boundary and repo.task(task_id).work_kind == kind:
        os._exit(77)
def fault(actual, operation_id):
    if actual == boundary:
        row = next(row for row in calls.rows() if row["operation_id"] == operation_id)
        task_kind = repo.task(row["task_id"]).work_kind
        if (task_kind == kind or kind == "summary" and "/summary/" in operation_id
                or kind == "decisions" and row["kind"] == "decisions"):
            os._exit(77)
calls = AsyncCalls(repo, fault=fault)
asyncio.run(run(repo, calls, hooks=hook))
raise RuntimeError("fault was not reached")
'''


@pytest.mark.parametrize("boundary,kind", (
    ("after_response_saved", "extract"), ("after_worker_result", "review"),
    ("after_science_commit", "review"),
    ("after_response_saved", "summary"), ("after_response_saved", "decisions"),
))
def test_science_real_process_exit_reuses_saved_work(tmp_path, boundary, kind):
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    repo = science_run(tmp_path, "literature_jev" if kind == "decisions" else "literature_summary")
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run([sys.executable, "-c", _SCIENCE_CRASH, str(source),
        str(repo.workspace.root), repo.run_id, boundary, kind], capture_output=True, text=True,
        timeout=60, env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"})
    assert result.returncode == 77, result.stdout + result.stderr
    calls = AsyncCalls(repo)
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert repo.observe().stopped
    assert not repo.observe().blocked_task_ids
    after = {row["operation_id"]: row for row in calls.rows()}
    for row in before:
        assert after[row["operation_id"]]["request"] == row["request"]
        assert after[row["operation_id"]]["response"] == row["response"]
        assert after[row["operation_id"]]["send_count"] == row["send_count"] == 1
