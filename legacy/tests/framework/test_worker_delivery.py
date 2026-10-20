"""Real worker graphs and HTTP ledger, with entirely local fake providers."""
import base64
import json

import pytest
from langchain_core.messages import HumanMessage, ToolMessage, messages_to_dict

from edara.framework.context.recorded import ScienceRecordedModel
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.providers.model_factory import backend_for, live_options
from edara.framework.providers import live
from edara.framework.storage.blobs import canonical
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.worker_delivery import collect_worker_delivery, verified_worker_request
from edara.framework.storage.workspace import dump
from live_candidate_fixture import LiveCandidateFixture
from test_source_read_feedback import SourceReadFixture


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_worker_result"])
def test_actual_science_worker_delivery_submits_and_recovers_once(tmp_path, monkeypatch, boundary):
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    task, interrupted = fixture.task, []

    def fault(point, identity):
        if boundary == "after_response_saved" and point == boundary and not interrupted and identity.endswith("/worker/4"):
            interrupted.append(identity)
            raise RuntimeError("delivery interruption")

    async def hook(point, identity):
        if boundary == "after_worker_result" and point == boundary and not interrupted:
            interrupted.append(identity)
            raise RuntimeError("delivery interruption")

    fixture.calls.fault = fault
    if boundary:
        with pytest.raises(RuntimeError, match="delivery interruption"):
            fixture.execute(hook)
        fixture.reopen()
    fixture.execute()
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded"
    with fixture.repo.workspace.connection() as db:
        proof = collect_worker_delivery(fixture.repo, db, task, fixture.calls.ids(task.task_id))
        assert {key[1] for key in proof.sources} >= set(fixture.span_ids)
        assert all("/summary/" not in key for key in proof.operation_ids)
        consumed = {row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE owner_id=?", (receipt.commit_id,))}
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert consumed == {row["operation_id"] for row in rows}
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == fixture.before_worker_spent + 140 * len(rows)
    before, sends = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == before and len(fixture.sent) == sends


@pytest.mark.parametrize("decoy", ["summary", "metadata", "working_history"])
def test_extract_read_receipt_and_nonworker_copies_do_not_prove_delivery(tmp_path, monkeypatch, decoy):
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    original = ScienceRecordedModel._agenerate
    summary_created = []

    async def omit(self, messages, **kwargs):
        if self.task.task_id != fixture.task.task_id:
            return await original(self, messages, **kwargs)
        originals = [message for message in messages if isinstance(message, ToolMessage) and message.name == "read_span"]
        if originals and decoy == "summary" and not summary_created:
            backend = backend_for(fixture.repo, self.task, purpose="summary")
            identity = self.operation_id + "/summary/only-original-bodies"
            summary_created.append(identity)
            await fixture.calls.invoke(identity, self.task,
                [HumanMessage(content=canonical({"kind": "quoted_working_history", "messages": messages_to_dict(originals)}).decode())],
                [], lambda: None, model_identity=backend._llm_type, **live_options(backend, output_limit=2000))
        changed = [message.model_copy(update={"content": "{}"}) if message in originals else message for message in messages]
        if originals and decoy != "summary":
            # Neither arbitrary user JSON nor an advisory archive grants source
            # delivery. These bytes really enter the worker wire in this test.
            changed.append(HumanMessage(content=canonical({"kind": decoy,
                "messages": messages_to_dict(originals), "advisory": True}).decode()))
        return await original(self, changed, **kwargs)

    monkeypatch.setattr(ScienceRecordedModel, "_agenerate", omit)
    with pytest.raises(FrameworkError) as failure:
        fixture.execute()
    assert failure.value.code == "source_delivery"
    assert fixture.repo.receipt(fixture.task.task_id) is None
    assert set(fixture.span_ids) <= {read.span_id for read in fixture.repo.science_reads(fixture.task.task_id)}
    with fixture.repo.workspace.connection() as db:
        proof = collect_worker_delivery(fixture.repo, db, fixture.task, fixture.calls.ids(fixture.task.task_id))
        assert not proof.sources
    if decoy == "summary":
        assert len(summary_created) == 1 and summary_created[0] not in proof.operation_ids
        assert fixture.calls.ledger.row(summary_created[0])["cost_microusd"] == 140


def test_candidate_assessment_uses_actual_wire_and_resume_does_not_resend(tmp_path, monkeypatch):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    task = fixture.prepare_candidate()
    fixture.execute(task)
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded"
    with fixture.repo.workspace.connection() as db:
        proof = collect_worker_delivery(fixture.repo, db, task, fixture.calls.ids(task.task_id))
        assert set(task.input_artifact_ids) <= proof.artifacts.keys()
        assert proof.sources and proof.packages
        consumption = [tuple(row) for row in db.execute("SELECT operation_id,owner_id FROM consumption WHERE run_id=? ORDER BY operation_id", (fixture.repo.run_id,))]
    rows, budget, sent = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(task)
    assert fixture.repo.receipt(task.task_id) == receipt
    assert fixture.calls.rows() == rows and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sent
    with fixture.repo.workspace.connection() as db:
        assert consumption == [tuple(row) for row in db.execute("SELECT operation_id,owner_id FROM consumption WHERE run_id=? ORDER BY operation_id", (fixture.repo.run_id,))]


@pytest.mark.parametrize("tamper", ["wire", "task", "purpose", "phase", "kind", "repair"])
def test_saved_worker_binding_and_nonworker_exclusions(tmp_path, monkeypatch, tamper):
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    fixture.execute()
    with fixture.repo.workspace.connection() as db:
        row = dict(fixture.repo._operation(db, fixture.task.task_id + "/worker/4"))
    request = fixture.repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
    if tamper == "wire":
        request["prepared_call"]["body"]["messages"][-1]["content"] = "Never sent"
    elif tamper == "task":
        request["task"]["goal"] = "Different task"
    elif tamper == "purpose":
        request["purpose"] = "policy"
    elif tamper == "phase":
        row["phase"] = "outcome_unknown"
    elif tamper == "kind":
        row["kind"] = "summary"
    else:
        row["operation_id"] += "/format-repair-2"
    row["request_ref"] = dump(fixture.repo.blobs.put(request))
    before = fixture.calls.rows(), fixture.calls.ledger.summary()
    if tamper in {"phase", "kind", "repair"}:
        assert verified_worker_request(fixture.repo, fixture.task, row) is None
    else:
        with pytest.raises(FrameworkError) as caught:
            verified_worker_request(fixture.repo, fixture.task, row)
        assert caught.value.code == "identity_conflict"
    assert (fixture.calls.rows(), fixture.calls.ledger.summary()) == before


@pytest.mark.parametrize("outcome", ["http_rejected", "unknown"])
def test_unsuccessful_transport_cannot_prove_delivery_or_refresh_reservation(tmp_path, monkeypatch, outcome):
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    sends = []

    async def reject(prepared, profile):
        sends.append(prepared)
        if outcome == "unknown":
            raise RuntimeError("fixture unknown transport outcome")
        return RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps({"error": "fixture rejected request"}).encode()).decode())

    monkeypatch.setattr(live, "send_raw", reject)
    with pytest.raises((FrameworkError, RuntimeError)):
        fixture.execute()
    identity = fixture.task.task_id + "/worker/0"
    row = fixture.calls.ledger.row(identity)
    assert row["phase"] == ("outcome_unknown" if outcome == "unknown" else "received_unsettled")
    assert row["send_count"] == 1 and row["reserved_microusd"] > 0 and row["cost_microusd"] is None
    with fixture.repo.workspace.connection() as db:
        assert verified_worker_request(fixture.repo, fixture.task, fixture.repo._operation(db, identity), db=db) is None
    held = fixture.calls.ledger.summary()["held_microusd"]
    fixture.reopen()
    with pytest.raises(FrameworkError) as repeated:
        fixture.execute()
    assert repeated.value.code == ("outcome_unknown" if outcome == "unknown" else "provider_http_error")
    assert len(sends) == 1 and fixture.calls.ledger.summary()["held_microusd"] == held
    assert fixture.calls.ledger.row(identity)["send_count"] == 1


@pytest.mark.parametrize("invalid_first_draft", [False, True])
def test_single_action_actual_source_delivery_survives_summary_and_tool_feedback(tmp_path, monkeypatch, invalid_first_draft):
    from test_single_action_agent import setup_agent, worker
    repo, task, clock, requests = setup_agent(tmp_path, monkeypatch, source=True, summarize=True,
        repair=invalid_first_draft, bound_acquisition=True)
    # The historical protocol fixture predates required acquisition outcomes.
    # Its local model must now report the exact gap it was actually assigned.
    sender = live.send_raw
    previous_draft = []

    async def response(prepared, profile):
        for wire_message in prepared.body["messages"]:
            try:
                tool = json.loads(wire_message.get("content", ""))
            except (ValueError, TypeError):
                continue
            if isinstance(tool, dict) and tool.get("type") == "tool_result" and tool.get("tool") == "ScienceDraft":
                # Bound acquisition shape errors use the existing ToolStrategy
                # feedback lane, not content-preserving format repair.
                assert invalid_first_draft and previous_draft
                assert "not submitted" in tool["content"]
                requests.append(prepared)
                clock.advance()
                body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps({"tool": "ScienceDraft", "arguments": {
                        **previous_draft[0], "kind": "acquire"}})}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
                return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                    body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        raw = await sender(prepared, profile)
        payload = json.loads(base64.b64decode(raw.body_base64))
        message = payload["choices"][0]["message"]
        value = json.loads(message["content"])
        if value.get("tool") == "ScienceDraft":
            package = repo.package(task)
            explicit = []
            for wire_message in prepared.body["messages"]:
                try:
                    result = json.loads(wire_message.get("content", ""))
                except (ValueError, TypeError):
                    continue
                if isinstance(result, dict) and result.get("type") == "tool_result" and result.get("tool") == "read_span":
                    explicit.append(json.loads(result["content"])["ref"]["span_id"])
            value["arguments"]["gap_results"] = [{"gap_id": identity, "status": "evidence_found",
                "span_ids": list(dict.fromkeys(explicit)),
                "explanation": "The exact source was acquired and read; independent review is still required."}
                for identity in package.acquisition_intent["request"]["gap_ids"]]
            message["content"] = json.dumps(value)
            previous_draft.append(value["arguments"])
            raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(payload).encode()).decode()})
        return raw

    monkeypatch.setattr(live, "send_raw", response)
    calls = AsyncCalls(repo)
    result = worker(repo, task, calls)
    with repo.workspace.connection() as db:
        proof = collect_worker_delivery(repo, db, task, result.call_ids)
        assert {(read.document_id, read.span_id, read.text_sha256) for read in result.read_set} <= proof.sources
        assert all("/summary/" not in identity and "/format-repair" not in identity for identity in proof.operation_ids)
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert any(row["kind"] == "summary" for row in rows)
    assert not any("/format-repair" in row["operation_id"] for row in rows)
    if invalid_first_draft:
        assert any(row["kind"] == "model" and row["response"] and any(call["name"] == "ScienceDraft" and call["args"].get("kind") == "ACQUIRE"
            for call in row["response"]["data"].get("tool_calls", ())) for row in rows)
    assert all(row["send_count"] == 1 and row["reserved_microusd"] == 0 for row in rows)
    before, budget, count = calls.rows(), calls.ledger.summary(), len(requests)
    assert worker(repo, task, calls) == result and repo.submit(task, result) == receipt
    assert calls.rows() == before and calls.ledger.summary() == budget and len(requests) == count
