"""Actual scientific Agent feedback, task reads, submission and checkpoint recovery."""
import asyncio
import base64
from copy import deepcopy
import json

import aiosqlite
import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.literature.parser import FixtureParser
from edara.framework.providers import live
from edara.framework.providers.science_fake import visible
from edara.framework.runtime.control import control_graph
from edara.framework.runtime.task_graph import task_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from live_candidate_fixture import wire_messages
from test_native_policy_schema import provided_live_workspace


class SourceReadFixture:
    def __init__(self, tmp_path, monkeypatch, *, stalled=False, foreign=False):
        self.repo, self.clock = provided_live_workspace(tmp_path, monkeypatch)
        monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **_: FixtureParser({}))
        self.calls = AsyncCalls(self.repo)
        self.sent, self.worker_contexts, self.feedback_messages = [], [], []
        self.stalled, self.foreign = stalled, foreign
        self.worker_step = 0
        self.policy_action = "dispatch"
        self.cancel_id = None
        monkeypatch.setattr(live, "send_raw", self.send)
        # Prior authorized readings make the run-wide coverage directory look
        # complete while the second worker still has no local reading receipts.
        prior = self.dispatch()
        self.documents = list(self.repo.documents(prior))[:4]
        self.span_ids = [doc.spans[0].span_id for doc in self.documents]
        for span_id in self.span_ids:
            self.repo.read_span(prior, span_id)
        self.policy_action, self.cancel_id = "cancel", prior.task_id
        self.control()
        self.policy_action = "dispatch"
        self.task = self.dispatch()
        assert not self.repo.science_reads(self.task.task_id)
        coverage_ids = {span for source in self.repo.package(self.task).material_coverage["sources"]
                        for span in source["actual_read_span_ids"]}
        assert set(self.span_ids) <= coverage_ids
        self.before_worker_spent = self.calls.ledger.summary()["spent_microusd"]

    def draft(self, count):
        span_id = self.span_ids[0]
        return {"kind": "extract", "text": "The supplied originals report a method under condition C.",
            "atoms": [{"key": "a", "mechanism": "Bounded method", "conditions": ["C"],
                       "effect": "Reported result", "span_ids": [span_id]}],
            "statements": [{"key": "s", "statement": "Applicability requires condition C",
                            "conditions": ["C"], "span_ids": [span_id]}],
            "relations": [{"key": "r", "atom_key": "a", "statement_key": "s", "relation": "bounds",
                           "reason": "The source preserves this condition", "conditions": ["C"]}],
            "source_screenings": [{"source_id": doc.source_id, "judgment": "relevant", "basis": "read_spans",
                "reason": "This source supplies the bounded method or condition.", "span_ids": [doc.spans[0].span_id]}
                for doc in self.documents[:count]]}

    async def send(self, prepared, profile):
        self.sent.append(prepared)
        self.clock.advance()
        messages = wire_messages(prepared.body["messages"])
        if not prepared.body.get("tools"):
            message = {"role": "assistant", "content": json.dumps({"kind": "working_summary",
                "notes": "Unresolved source reads remain obligations; the directory is not a local receipt."})}
            finish = "stop"
        elif any(tool["function"]["name"] == "DecisionDraft" for tool in prepared.body["tools"]):
            value = ({"action": "cancel", "cancel_task_ids": [self.cancel_id], "reason": "Replace the fixture reader."}
                     if self.policy_action == "cancel" else {"action": "dispatch", "role": "evidence",
                         "work_kind": "extract", "targets": ["method"], "reason": "Extract the imported originals."})
            message, finish = self.response("DecisionDraft", value), "tool_calls"
        else:
            _, context, _ = visible(messages)
            self.worker_contexts.append(deepcopy(context))
            self.feedback_messages.extend(message for message in messages if isinstance(message, ToolMessage)
                                          and message.name == "ScienceDraft" and "not submitted" in str(message.content))
            step = self.worker_step
            self.worker_step += 1
            if self.foreign:
                assert step == 0
                value = self.draft(3)
                value["source_screenings"][0]["source_id"] = "foreign-source"
                name = "ScienceDraft"
            elif self.stalled:
                assert step < 2, "No-progress feedback must stop before a third paid answer"
                name, value = "ScienceDraft", self.draft(3 if step == 0 else 4)
                value["text"] += f" Wording version {step}."
            elif step in (0, 4, 8):
                name, value = "ScienceDraft", self.draft(3 if step == 0 else 4)
            elif step in (1, 2, 3, 7):
                name, value = "read_span", {"span_id": self.span_ids[3 if step == 7 else step - 1]}
            else:
                assert step in (5, 6)
                name, value = "catalog", {}
            message, finish = self.response(name, value), "tool_calls"
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    def response(self, name, value):
        return {"role": "assistant", "content": None, "tool_calls": [{"id": f"read-feedback-{len(self.sent)}",
            "type": "function", "function": {"name": name, "arguments": json.dumps(value)}}]}

    def control(self):
        async def noop(*_):
            pass

        async def execute():
            with self.repo.workspace.connection() as db:
                ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (self.repo.run_id,)).fetchone()[0]
            async with AsyncSqliteSaver.from_conn_string(str(self.repo.root / "checkpoints.sqlite")) as saver:
                return await control_graph(self.repo, self.calls, saver, noop).ainvoke({"round_index": ordinal},
                    {"configurable": {"thread_id": f"{self.repo.run_id}/control/{ordinal}"}}, durability="sync")
        return asyncio.run(execute())

    def dispatch(self):
        return self.repo.task(self.control()["decision"]["task_ids"][0])

    def execute(self, hook=None):
        async def noop(*_):
            pass

        async def execute():
            serde = JsonPlusSerializer(allowed_msgpack_modules=[("edara.framework.domain.science", "ScienceDraft")])
            async with aiosqlite.connect(self.repo.root / "checkpoints.sqlite") as db:
                saver = AsyncSqliteSaver(db, serde=serde)
                app = task_graph(self.task, self.repo, self.calls, None, saver, hook or noop)
                config = {"configurable": {"thread_id": f"{self.repo.run_id}/task/{self.task.task_id}"}}
                snapshot = await app.aget_state(config)
                return await app.ainvoke(None if snapshot.values else {"task_id": self.task.task_id},
                                         config, durability="sync")
        return asyncio.run(execute())

    def reopen(self):
        self.repo = Workspace(self.repo.workspace.root, clock=self.clock).run(self.repo.run_id)
        self.calls = AsyncCalls(self.repo)

    def facts(self):
        with self.repo.workspace.connection() as db:
            consumed = [tuple(row) for row in db.execute("SELECT operation_id,owner_id FROM consumption WHERE run_id=? ORDER BY operation_id", (self.repo.run_id,))]
            scopes = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
        return self.calls.rows(), self.calls.ledger.summary(), consumed, scopes


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_worker_result"])
def test_two_source_read_defects_recover_in_same_task_and_submit(tmp_path, monkeypatch, boundary):
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    task = fixture.task
    interrupted = []

    def fault(point, identity):
        if (boundary == "after_response_saved" and point == boundary and not interrupted
                and identity == task.task_id + "/worker/4"):
            interrupted.append(identity)
            raise RuntimeError("source read feedback interruption")

    async def hook(point, identity):
        if boundary == "after_worker_result" and point == boundary and not interrupted:
            interrupted.append(identity)
            raise RuntimeError("source read feedback interruption")

    fixture.calls.fault = fault
    if boundary:
        with pytest.raises(RuntimeError, match="source read feedback interruption"):
            fixture.execute(hook)
        assert fixture.repo.receipt(task.task_id) is None
        at_cut = fixture.calls.rows()
        sent_at_cut = len(fixture.sent)
        if boundary == "after_response_saved":
            row = fixture.calls.ledger.row(interrupted[0])
            assert row["phase"] == "received_unsettled" and row["raw_response"]
            assert row["cost_microusd"] is None and row["reserved_microusd"] > 0
        fixture.reopen()
        fixture.execute()
        if boundary == "after_worker_result":
            assert len(fixture.sent) == sent_at_cut
            assert [{key: value for key, value in row.items() if key != "consumed_by"}
                    for row in fixture.calls.rows()] == [
                {key: value for key, value in row.items() if key != "consumed_by"} for row in at_cut]
    else:
        fixture.execute()
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded"
    assert fixture.worker_step == 9
    assert set(fixture.span_ids) <= {read.span_id for read in fixture.repo.science_reads(task.task_id)}
    assert fixture.feedback_messages
    assert any(all(span in message.content for span in fixture.span_ids[:3])
               for message in fixture.feedback_messages)
    assert fixture.worker_contexts[0].get("source_read_feedback") is None
    assert all(span in fixture.worker_contexts[1]["source_read_feedback"] for span in fixture.span_ids[:3])
    assert fixture.span_ids[3] in fixture.worker_contexts[5]["source_read_feedback"]
    assert fixture.span_ids[3] in fixture.worker_contexts[7]["source_read_feedback"]
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert len([row for row in rows if row["kind"] == "model"]) == 9
    assert any(row["kind"] == "summary" for row in rows)
    # At least one summary occurs while the second exact obligation is active.
    assert any("/worker/6/summary/" in row["operation_id"] or "/worker/7/summary/" in row["operation_id"] for row in rows)
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == fixture.before_worker_spent + 140 * len(rows)
    with fixture.repo.workspace.connection() as db:
        consumed = [row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE owner_id=?", (receipt.commit_id,))]
        assert set(consumed) == {row["operation_id"] for row in rows} and len(consumed) == len(rows)
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0] == 0
    before, sent = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == before and len(fixture.sent) == sent


def test_source_read_feedback_stops_without_new_actual_reads_and_does_not_refresh_on_resume(tmp_path, monkeypatch):
    fixture = SourceReadFixture(tmp_path, monkeypatch, stalled=True)
    for attempt in range(2):
        with pytest.raises(FrameworkError, match="no new actual readings") as failure:
            fixture.execute()
        assert failure.value.code == "unread_source"
        assert fixture.worker_step == 2
        assert fixture.repo.receipt(fixture.task.task_id) is None
        assert not fixture.repo.science_reads(fixture.task.task_id)
        rows = [row for row in fixture.calls.rows() if row["task_id"] == fixture.task.task_id]
        assert len(rows) == 2 and all(row["send_count"] == 1 and row["cost_microusd"] == 140 for row in rows)
        assert fixture.calls.ledger.summary()["spent_microusd"] == fixture.before_worker_spent + 280
        if attempt == 0:
            before = fixture.facts()
            fixture.reopen()
        else:
            assert fixture.facts() == before


def test_source_read_feedback_does_not_swallow_foreign_source_scope(tmp_path, monkeypatch):
    fixture = SourceReadFixture(tmp_path, monkeypatch, foreign=True)
    with pytest.raises(FrameworkError) as failure:
        fixture.execute()
    assert failure.value.code == "scope_violation"
    assert fixture.worker_step == 1
    assert fixture.repo.receipt(fixture.task.task_id) is None
