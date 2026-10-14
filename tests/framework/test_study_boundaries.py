"""Study boundaries reached through actual Policy grants and recorded model calls."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import json
import sqlite3

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.execution import ExperimentCommitment
from edara.framework.domain.study import StudyDraft, StudyResult
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.experiments.study_service import StudyJobService
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace
from offline_guard import allow_fixture_endpoint
from test_study_integration import make_study, finish
from test_subject_transport import FixtureProcess


class BoundaryReached(BaseException):
    pass


def pending_specification(tmp_path):
    repo = make_study(tmp_path, "study_supported")
    calls, selected = AsyncCalls(repo), []
    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if task.work_kind == "specify_experiment" and boundary == "after_worker_result":
            selected.append(task)
            raise BoundaryReached()
    with pytest.raises(BoundaryReached):
        asyncio.run(run(repo, calls, StudyJobService(repo), hooks=hook))
    task = selected[0]
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id and row["response"]]
    raw = next(call["args"] for row in reversed(rows)
               for call in row["response"]["data"].get("tool_calls", ()) if call["name"] == "StudyDraft")
    result = StudyResult(draft=StudyDraft.model_validate(raw), read_set=repo.science_reads(task.task_id),
                         artifact_read_set=repo.proposal_reads(task.task_id), call_ids=calls.ids(task.task_id))
    assert repo.receipt(task.task_id) is None
    return repo, task, calls, result


def record_adversarial_draft(repo, task, calls, result, value, suffix):
    """The adversarial draft is an actual saved response, with full original input."""
    draft = StudyDraft.model_validate(value)
    context = ContextBuilder(repo).build(task)
    async def send():
        return AIMessage(content=draft.model_dump_json(), response_metadata={"simulation_cost_microusd": 20})
    operation = task.task_id + "/adversarial/" + suffix
    asyncio.run(calls.invoke(operation, task, [HumanMessage(content=json.dumps(context, sort_keys=True))],
                             [], send, model_identity="study-boundary-adversarial-fixture/v1"))
    return result.model_copy(update={"draft": draft, "call_ids": (*result.call_ids, operation)}), operation


def test_changed_scientific_contrast_is_rejected_after_recording_response(tmp_path):
    repo, task, calls, result = pending_specification(tmp_path)
    original = result.draft.model_dump(mode="json")
    changes = {
        "direction": {"direction": "higher"},
        "group_order": {"baseline_group": original["analysis_spec"]["candidate_group"],
                        "candidate_group": original["analysis_spec"]["baseline_group"]},
        "pairing": {"pairing_keys": ["unit_id", "repetition", "unapproved_cluster"]},
    }
    for name, fields in changes.items():
        value = deepcopy(original)
        value["analysis_spec"].update(fields)
        bad, operation = record_adversarial_draft(repo, task, calls, result, value, name)
        with pytest.raises(FrameworkError) as rejected:
            repo.submit(task, bad)
        assert rejected.value.code == "definition_gap"
        assert repo.receipt(task.task_id) is None
        assert not repo.inspect("spec") and not repo.inspect("commitment") and not repo.inspect("study_job")
        row = ResourceLedger(repo).row(operation)
        assert row["send_count"] == 1 and row["cost_microusd"] == 20 and row["consumed_by"] == ()


def test_parameter_truth_injection_cannot_reach_an_actual_backend(tmp_path):
    repo, task, calls, result = pending_specification(tmp_path)
    value = result.draft.model_dump(mode="json")
    value["spec"]["parameters"]["evaluator_truth"] = {"initial-1": 0}
    bad, operation = record_adversarial_draft(repo, task, calls, result, value, "private-parameter")
    # Either scientific admission or the final actual execution-input check may
    # reject it. Both must happen before a Docker/Subject side effect.
    try:
        repo.submit(task, bad)
    except FrameworkError as error:
        assert error.code in {"resource_scope", "definition_gap", "spec_scope"}
    else:
        output = asyncio.run(run(repo, calls, StudyJobService(repo), resume=True))
        assert any(failure["code"] == "resource_scope" for failure in output["failures"]), output.get("failures")
    assert not repo.inspect("study_job")
    assert not [row for row in calls.rows() if row["kind"] in {"job", "subject"}]
    assert ResourceLedger(repo).row(operation)["response"] is not None


def test_frozen_commitment_binds_private_truth_and_rejects_cross_run_blob(tmp_path):
    repo = make_study(tmp_path, "study_supported")
    calls, admitted = AsyncCalls(repo), []
    async def hook(boundary, _task_id):
        if boundary == "after_policy_decision":
            tasks = [task for task in repo.tasks() if task.work_kind == "execute_experiment"]
            if tasks:
                admitted.append(tasks[0])
                raise BoundaryReached()
    with pytest.raises(BoundaryReached):
        asyncio.run(run(repo, calls, StudyJobService(repo), hooks=hook))
    task = admitted[0]
    commitment = ExperimentCommitment.model_validate_json(repo.inspect("commitment")[0]["data"])
    resource_records = {row["resource_id"]: json.loads(row["data"]) for row in repo.inspect("resource")}
    assert len(commitment.evaluator_resource_ids) == 1
    truth = resource_records[commitment.evaluator_resource_ids[0]]
    assert truth["visibility"] == "evaluator"
    frozen = next(item for item in commitment.resource_manifest.files if item.name == truth["resource_id"])
    assert frozen.visibility == "evaluator" and frozen.content == ScopedBlob.model_validate(truth["content"])
    request = repo.execution_request(task)
    assert all(key not in json.dumps(request.input_data) for key in ("evaluator_truth", "reference_answer"))
    assert commitment.evaluator_resource_ids[0] not in json.dumps(request.model_dump(mode="json"))
    for row in calls.rows():
        assert truth["resource_id"] not in json.dumps(row["request"])
    other = repo.workspace.create_run("study_supported", "study")
    ref = ScopedBlob.model_validate(truth["content"])
    with pytest.raises(FrameworkError) as cross_run:
        other.blobs.get(ref)
    assert cross_run.value.code == "unauthorized"
    with other.workspace.connection() as db:
        with pytest.raises(FrameworkError):
            other._resource(db, truth["resource_id"])
    with pytest.raises(FrameworkError):
        other.execution_request(task)
    assert not repo.inspect("study_job") and not other.inspect("study_job")


def test_full_http_study_sends_only_approved_wire_and_reuses_every_response(tmp_path):
    server = FixtureProcess(tmp_path / "http")
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("study", 100000)
    workspace.configure_account("fake")
    repo = workspace.create_run("study_api", "study")
    repo.configure_subject_endpoint(server.endpoint)
    calls, jobs = AsyncCalls(repo), StudyJobService(repo)
    try:
        with allow_fixture_endpoint("127.0.0.1", server.port):
            output = finish(repo, calls, jobs)
        assert not output.get("failures"), output.get("failures")
        assert output["observation"]["stopped"]
        rows = [row for row in calls.rows() if row["kind"] == "subject"]
        assert len(rows) == 16 and all(row["send_count"] == 1 for row in rows)
        assert server.counts() == (16, 16)
        with sqlite3.connect(server.database) as db:
            received = [row[0] for row in db.execute("SELECT body FROM receptions ORDER BY request_id")]
        assert sorted(received) == sorted(base64.b64decode(row["request"]["wire_base64"]) for row in rows)
        assert all(set(json.loads(body)) == {"item_id", "prompt", "condition", "repetition", "subject", "round", "context", "history"}
                   for body in received)
        assert all(json.loads(body)["history"] == [] for body in received)
        assert {(json.loads(body)["item_id"], json.loads(body)["condition"]) for body in received} == {
            (f"item-{index}", group) for index in range(1, 9) for group in ("baseline", "candidate")}
        commitment = ExperimentCommitment.model_validate_json(repo.inspect("commitment")[0]["data"])
        with repo.workspace.connection() as db:
            frozen_input = repo._resource(db, commitment.resource_ids[0])
        allowed = repo.blobs.get(ScopedBlob.model_validate(frozen_input["content"]))
        prompts = {item["item_id"]: item["prompt"] for item in allowed["subject_items"]}
        contexts = {item["group"]: item["context"] for item in allowed["conditions"]}
        for body in received:
            payload = json.loads(body)
            assert payload["prompt"] == prompts[payload["item_id"]]
            assert payload["context"] == [contexts[payload["condition"]]]
            assert all(private not in body.decode() for private in commitment.evaluator_resource_ids)
        assert repo.inspect("analysis")[0]["data"]["n"] == 8
        assert repo.inspect("verification")[0]["data"]["status"] == "verified"
        frozen_rows = calls.rows()
        frozen_results = repo.inspect("result")
        with allow_fixture_endpoint("127.0.0.1", server.port):
            asyncio.run(run(repo, calls, jobs, resume=True))
        assert calls.rows() == frozen_rows and repo.inspect("result") == frozen_results
        assert server.counts() == (16, 16)
    finally:
        server.close()
