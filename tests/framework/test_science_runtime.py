"""Offline science routes, tool boundaries and context-independent fake logic."""
from __future__ import annotations

import json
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
    for name in SCIENCE_PROFILES:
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
             tool("read_span", {"text": text, "ref": {"span_id": "span-a"}}))
    name, draft = ScienceFakeModel._science_worker(worker_messages("review", text=text, artifacts=artifacts, tools=tools))
    assert draft["reviews"][0]["verdict"] == "rejected"
    artifacts[0]["data"]["relation"] = "contradicts"
    _, draft = ScienceFakeModel._science_worker(worker_messages("review", text=text, artifacts=artifacts,
        uncertain=True, tools=(tools[0], tool("read_span", {"text": text, "ref": {"span_id": "span-a", "uncertain": True}}))))
    assert draft["reviews"][0]["verdict"] == "insufficient"


def test_summary_receipts_preserve_local_tool_choice():
    messages = worker_messages("acquire")
    messages.append(HumanMessage(content=json.dumps({"kind": "working_memory", "tool_results": [{
        "name": "search", "tool_call_id": "search-result", "content": {
            "search_id": "saved-search", "candidates": [{"title": "M"}], "status": "ok"}}]})))
    assert ScienceFakeModel._science_worker(messages) == ("acquire", {"search_id": "saved-search", "candidate_index": 0})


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
