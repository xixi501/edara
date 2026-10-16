"""The actual final-tool schema and its pre-dispatch validator share task scope."""
from copy import deepcopy
import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.science_output import draft_schema, validate_draft
from edara.framework.runtime.science import validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from test_single_action_agent import setup_agent, worker


ATOM = {"key": "atom", "mechanism": "Source mechanism", "conditions": ["Condition C"],
        "effect": "Reported effect", "span_ids": ["span-1"]}
STATEMENT = {"key": "statement", "statement": "The source reports a conditional effect.",
             "conditions": ["Condition C"], "span_ids": ["span-1"]}
RELATION = {"key": "relation", "atom_key": "atom", "statement_key": "statement",
            "relation": "supports", "reason": "Only under the source condition"}
REVIEW = {"artifact_id": "artifact-1", "verdict": "insufficient", "reason": "More source context is needed", "span_ids": ["span-1"]}
MIXED = {"kind": "acquire", "text": "Obtained the requested source.",
         "atoms": [ATOM], "statements": [STATEMENT], "relations": [RELATION]}


def task(kind):
    return SimpleNamespace(work_kind=kind, role="reviewer" if kind == "review" else "evidence")


@pytest.mark.parametrize("kind,fields", [
    ("acquire", {}),
    ("extract", {"atoms": [ATOM], "statements": [STATEMENT], "relations": [RELATION]}),
    ("review", {"reviews": [REVIEW]}),
    ("synthesize", {"artifact_ids": ["reviewed-relation"], "conclusion": "unknown"}),
    ("resolve_gap", {"artifact_ids": ["reviewed-relation"], "gap_resolved": True}),
])
def test_task_final_schema_and_validator_preserve_legal_scientific_outputs(kind, fields):
    schema = draft_schema(kind)
    assert schema["title"] == "ScienceDraft" and schema["properties"]["kind"] == {"type": "string", "const": kind}
    value = {"kind": kind, "text": "Task-scoped outcome", **deepcopy(fields)}
    parsed = validate_draft(value, task(kind))
    assert type(parsed) is ScienceDraft and parsed == ScienceDraft.model_validate(value)
    validate_batch(AIMessage(content="", tool_calls=[{"id": "draft", "name": "ScienceDraft", "args": value}]), task(kind), None)
    for field in ("atoms", "statements", "relations", "reviews"):
        permitted = (kind == "extract" and field != "reviews") or (kind == "review" and field == "reviews")
        assert ("const" not in schema["properties"][field]) == permitted
    if kind == "acquire":
        assert set(schema.get("$defs", {})) == {"GapAcquisitionResult"}
    elif kind not in {"extract", "review"}:
        assert "$defs" not in schema
    if kind == "review":
        assert "reviews" in schema["required"]
    if kind != "resolve_gap":
        assert schema["properties"]["gap_resolved"]["const"] is False


@pytest.mark.parametrize("field,item", [("atoms", ATOM), ("statements", STATEMENT), ("relations", RELATION), ("reviews", REVIEW)])
def test_acquisition_cannot_emit_another_work_kinds_scientific_objects(field, item):
    value = {"kind": "acquire", "text": "Source acquisition completed", field: [item]}
    assert draft_schema("acquire")["properties"][field]["const"] == []
    with pytest.raises(FrameworkError) as failure:
        validate_batch(AIMessage(content="", tool_calls=[{"id": "draft", "name": "ScienceDraft", "args": value}]), task("acquire"), None)
    assert failure.value.code == "scope_violation" and field in str(failure.value)
    assert "separately authorized" in str(failure.value)
    assert value[field] == [item]  # Rejection does not delete scientific content.


def test_wrong_kind_and_invalid_fields_report_exact_task_constraints():
    with pytest.raises(FrameworkError, match="authorized role/work kind") as wrong_kind:
        validate_draft({"kind": "extract", "text": "Change the work kind"}, task("acquire"))
    assert wrong_kind.value.code == "scope_violation"
    for malformed, location in (({"kind": "ACQUIRE", "text": "A complete response"}, "kind"),
                                ({"kind": "extract", "text": "An incomplete atom", "atoms": [{"key": "atom"}]}, "atoms.0.mechanism")):
        with pytest.raises(FrameworkError) as failure:
            validate_draft(malformed, task(malformed["kind"].lower()))
        assert failure.value.code == "invalid_model_output" and location in str(failure.value)
    with pytest.raises(FrameworkError) as closure:
        validate_draft({"kind": "acquire", "text": "Read a source", "gap_resolved": True}, task("acquire"))
    assert closure.value.code == "scope_violation"


def test_live_acquisition_draft_overreach_is_not_repaired_or_submitted(tmp_path, monkeypatch):
    repo, authorized, _, requests = setup_agent(tmp_path, monkeypatch,
        invalid={"tool": "ScienceDraft", "arguments": deepcopy(MIXED)}, bound_acquisition=True)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, authorized, calls)
    assert failure.value.code == "scope_violation"
    assert all(name in str(failure.value) for name in ("atoms", "statements", "relations"))
    row = calls.ledger.row(authorized.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140
    assert row["response"]["data"]["tool_calls"][0]["args"] == MIXED
    body = row["request"]["prepared_call"]["body"]
    wire_contract = json.loads(body["messages"][0]["content"])["output_contract"]
    draft = next(branch["properties"]["arguments"] for branch in wire_contract["oneOf"]
                 if branch["properties"]["tool"]["const"] == "ScienceDraft")
    assert draft["properties"]["kind"]["const"] == "acquire"
    assert all(draft["properties"][field]["const"] == [] for field in ("atoms", "statements", "relations"))
    assert "$defs" not in draft  # LangChain inlines the actual wire tool schema.
    assert "gap_results" in draft["required"]
    assert draft["properties"]["gap_results"]["minItems"] == len(repo.package(authorized).gaps)
    assert any("separately authorized extraction" in message["content"] for message in body["messages"])
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (authorized.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM science_artifacts WHERE task_id=?", (authorized.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tools WHERE task_id=?", (authorized.task_id,)).fetchone()[0] == 0
    assert repo.receipt(authorized.task_id) is None and len(requests) == 2
    with pytest.raises(FrameworkError) as replay:
        worker(repo, authorized, AsyncCalls(repo))
    assert replay.value.code == "scope_violation" and len(requests) == 2
