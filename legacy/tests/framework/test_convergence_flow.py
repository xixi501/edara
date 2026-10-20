"""Current research contracts share the native host, gates and recovery ledger.

All provider replies and source bytes are deterministic local fixtures. This
checks engineering integration, not real-model research or summary quality.
"""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.runtime.host import run
from edara.framework.storage.review_workflow import complete
from edara.framework.storage.scientific_validation import state as validation_state
import test_live_execution
from test_independent_research import independent_fixture
from test_materials_only_validation import _new_extraction
from test_scientific_coverage_integration import strict_model


def _decision(packet):
    """Choose only from the actual native menu, without reading repository state."""
    offers = packet["legal_actions"]
    for action in ("close_gaps", "select"):
        chosen = next((item for item in offers if item["action"] == action), None)
        if chosen is not None:
            break
    else:
        chosen = None
        for kind in ("review", "extract", "resolve_gap", "synthesize", "check_candidate",
                     "candidate", "compare_candidates", "method", "plan", "review_proposal", "acquire"):
            chosen = next((item for item in offers if item["action"] == "dispatch" and (
                item.get("work_kind") == kind or any(
                    assignment["work_kind"] == kind for assignment in item.get("assignments", ())))), None)
            if chosen is not None:
                break
        if chosen is None:
            chosen = next((item for item in offers if item["action"] == "wait"), None)
        if chosen is None:
            chosen = next(item for item in offers if item["action"] == "stop")
    value = deepcopy(chosen)
    if grant := value.pop("acquisition_scope", None):
        value["acquisition"] = {"gap_ids": grant["gap_ids"], "method": "external_search",
            "target_ids": [], "expected_change": "Inspect the scoped synthetic source before independent review."}
    value["reason"] = "Continue the current source-bound research through the native authorized action."
    return value


def _install_sender(fixture, monkeypatch):
    worker = fixture.send
    memory_reads = []

    async def sender(prepared, profile):
        if profile.profile_id not in {"policy", "summary"}:
            return await worker(prepared, profile)
        fixture.clock.advance()
        fixture.sent.append(prepared)
        if profile.profile_id == "summary":
            message = {"role": "assistant", "content": json.dumps({"kind": "working_summary",
                "notes": "The source conditions and unresolved obligations remain mandatory; this note grants no scientific acceptance."})}
            finish = "stop"
        else:
            messages = prepared.body["messages"]
            packet = json.loads(next(row["content"] for row in messages if row["role"] == "user"))
            tools = [json.loads(row["content"]) for row in messages if row["role"] == "tool"]
            if packet["round_index"] == 0 and not tools:
                name, arguments = "search_memory", {"query": "", "kind": "scientific"}
            elif packet["round_index"] == 0 and len(tools) == 1:
                result = tools[0]["result"]
                assert result["results"] and result["advisory"]
                name, arguments = "read_memory", {
                    "memory_id": result["results"][0]["memory_id"], "summarize": True}
            else:
                if packet["round_index"] == 0:
                    memory_reads.append(tools[-1]["result"])
                name, arguments = "DecisionDraft", _decision(packet)
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"convergence-call-{len(fixture.sent)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
            finish = "tool_calls"
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={"content-type": "application/json"},
            body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
            request_fingerprint=prepared.request_fingerprint)

    monkeypatch.setattr(live, "send_raw", sender)
    return memory_reads


def _durable_state(repo, calls):
    with repo.workspace.connection() as db:
        rows = {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("operations", "consumption", "tools", "scopes", "metadata")}
    return calls.rows(), calls.ledger.summary(), rows, repo.snapshot()


def test_independent_coverage_memory_proposal_and_checkpoint_replay(tmp_path, monkeypatch):
    strict_model(monkeypatch)
    _new_extraction(monkeypatch)
    # The full strict comparison carries more than the narrow candidate-only
    # fixture's 100k byte/framing allowance. Freeze an explicit synthetic 200k
    # model before run creation; the real preparation and budget gates remain.
    base_config = test_live_execution.config
    monkeypatch.setattr(test_live_execution, "config", lambda: base_config().model_copy(update={
        "models": {role: model.model_copy(update={"context_window": 200000})
                   for role, model in base_config().models.items()}}))
    fixture = independent_fixture(tmp_path, monkeypatch, memory=True)
    memory_reads = _install_sender(fixture, monkeypatch)
    repo, calls = fixture.repo, fixture.calls
    settings = repo.runtime_settings()
    assert settings["scientific_validation"]["mode"] == "independent_research"
    assert settings["scientific_coverage_contract"] == "edara.scientific-coverage/v1"
    assert settings["memory_contract"] == "edara.research-memory/v1"
    scope = settings["scientific_validation"]["validation_scope"]
    with repo.workspace.connection() as db:
        assert not validation_state(repo, db)["search_completed"]
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT predecessor_run_id FROM research_run_bindings").fetchone()[0] is None
    assert {item["work_kind"] for item in repo.legal_actions(repo.observe())
            if item["action"] == "dispatch"} == {"acquire"}

    interrupted = []

    async def interrupt(boundary, task_id):
        if boundary == "after_worker_result" and repo.task(task_id).work_kind == "extract":
            interrupted.append(task_id)
            raise RuntimeError("Saved extraction response before scientific submission")

    with pytest.raises(RuntimeError, match="Saved extraction response"):
        premature = asyncio.run(run(repo, calls, hooks=interrupt))
        pytest.fail("Native host returned before the extraction interruption: " + json.dumps({
            "failures": premature.get("failures"), "resource_waits": premature.get("resource_waits"),
            "observation": premature["observation"]}, ensure_ascii=False))
    assert len(interrupted) == 1
    extract_id = interrupted[0]
    assert repo.receipt(extract_id) is None
    assert not repo.inspect("candidate")
    saved_calls = {row["operation_id"]: row for row in calls.rows() if row["task_id"] == extract_id}
    assert saved_calls and all(row["send_count"] == 1 for row in saved_calls.values())
    saved_reads = repo.science_reads(extract_id)
    assert saved_reads
    assert memory_reads and memory_reads[0]["advisory"]
    assert memory_reads[0]["summary"]["status"] == "ready"

    fixture.reopen()
    repo, calls = fixture.repo, fixture.calls
    output = asyncio.run(run(repo, calls, resume=True))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert output["observation"]["stopped"]
    assert repo.receipt(extract_id).status == "recorded"
    assert repo.science_reads(extract_id) == saved_reads
    recovered = {row["operation_id"]: row for row in calls.rows() if row["task_id"] == extract_id}
    assert recovered.keys() == saved_calls.keys()
    for identity, row in saved_calls.items():
        assert {key: value for key, value in recovered[identity].items() if key != "consumed_by"} == {
            key: value for key, value in row.items() if key != "consumed_by"}

    view = repo.observe().research[0]
    assert complete(view), output.get("failures")
    manifest = view["proposal"]["manifest"]
    assert manifest["status"] == "accepted" and manifest["experiment_status"] == "not_run"
    assert manifest["validation_obligations"]
    kinds = {task.work_kind for task in repo.tasks()}
    assert {"acquire", "extract", "review", "resolve_gap", "synthesize", "candidate",
            "check_candidate", "compare_candidates", "method", "plan", "review_proposal"} <= kinds
    artifacts = repo.inspect("proposal")
    assert len([item for item in artifacts if item["kind"] == "candidate"]) == 2
    assert {"assessment_challenge", "comparison_challenge", "proposal_review_challenge"} <= {
        item["kind"] for item in artifacts}
    for item in artifacts:
        if item["kind"] not in {"assessment", "assessment_challenge"}:
            continue
        assessment = item["data"]
        coverage = assessment["material_coverage"]
        assert coverage["exploration"]["search_refs"] and coverage["module_coverage"]
        assert all(ref["run_id"] == repo.run_id for ref in coverage["exploration"]["search_refs"])
        assert assessment["claims"] and assessment["contribution"]["nearest_work"]
        assert len(assessment["rubrics"]) == 14
        assert repo.package(repo.task(item["task_id"])).validation_scope == scope
    with repo.workspace.connection() as db:
        assert validation_state(repo, db)["search_completed"]
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM jobs").fetchone()
        assert {row[0] for row in db.execute("SELECT name FROM tools")} >= {"search_memory", "read_memory"}
    assert calls.ledger.summary()["held_microusd"] == 0
    assert all(row["send_count"] == 1 for row in calls.rows())

    before, sent = _durable_state(repo, calls), len(fixture.sent)
    fixture.reopen()
    asyncio.run(run(fixture.repo, fixture.calls, resume=True))
    assert _durable_state(fixture.repo, fixture.calls) == before
    assert len(fixture.sent) == sent
