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
    def __init__(self, tmp_path, monkeypatch, *, stalled=False, foreign=False, catalogue=None, scientific=False):
        self.scientific = scientific
        if scientific:
            import test_native_policy_schema as setup_module
            from edara.framework.domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
            original_preview = setup_module.preview

            def coverage_preview(*args, **kwargs):
                value = original_preview(*args, **kwargs)
                value["config"]["scientific_coverage_contract"] = SCIENTIFIC_COVERAGE_CONTRACT
                return value

            with monkeypatch.context() as setup_patch:
                setup_patch.setattr(setup_module, "preview", coverage_preview)
                self.repo, self.clock = provided_live_workspace(tmp_path, monkeypatch)
        else:
            self.repo, self.clock = provided_live_workspace(tmp_path, monkeypatch)
        monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **_: FixtureParser({}))
        self.calls = AsyncCalls(self.repo)
        self.sent, self.worker_contexts, self.feedback_messages = [], [], []
        self.stalled, self.foreign = stalled, foreign
        self.catalogue = catalogue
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
        if catalogue:
            from test_science_storage import candidate
            # An unavailable scoped source is present in the real coverage
            # projection, but cannot enter the parsed-only author grant.
            with self.repo.workspace.transaction() as db:
                source = self.repo._register_source(db, candidate("catalogue-only", provider="arxiv",
                    arxiv_id="2601.00001v1", title="Scoped report whose fulltext is unavailable"), "method")
            self.catalogue_source = source.source_id
        self.task = self.dispatch()
        assert not self.repo.science_reads(self.task.task_id)
        coverage_ids = {span for source in self.repo.package(self.task).material_coverage["sources"]
                        for span in source["actual_read_span_ids"]}
        assert set(self.span_ids) <= coverage_ids
        self.before_worker_spent = self.calls.ledger.summary()["spent_microusd"]

    def draft(self, count):
        span_id = self.span_ids[0]
        value = {"kind": "extract", "text": "The supplied originals report a method under condition C.",
            "atoms": [{"key": "a", "mechanism": "Bounded method", "conditions": ["C"],
                       "effect": "Reported result", "span_ids": [span_id]}],
            "statements": [{"key": "s", "statement": "Applicability requires condition C",
                            "conditions": ["C"], "span_ids": [span_id]}],
            "relations": [{"key": "r", "atom_key": "a", "statement_key": "s", "relation": "bounds",
                           "reason": "The source preserves this condition", "conditions": ["C"]}],
            "source_screenings": [{"source_id": doc.source_id, "judgment": "relevant", "basis": "read_spans",
                "reason": "This source supplies the bounded method or condition.", "span_ids": [doc.spans[0].span_id]}
                for doc in self.documents[:count]]}
        if self.scientific:
            value["extraction_coverage"] = [{"source_id": document.source_id, "document_id": document.document_id,
                "module_id": "bounded-method", "module_kind": "method",
                "status": "extracted" if document == self.documents[0] else "pending",
                "reason": "The exact mechanism is source-bound; other source modules still require reading.",
                "span_ids": [span_id] if document == self.documents[0] else [],
                "atom_keys": ["a"] if document == self.documents[0] else [],
                "statement_keys": ["s"] if document == self.documents[0] else [],
                "relation_keys": ["r"] if document == self.documents[0] else []}
                for document in self.repo.documents(self.task)]
        return value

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
            if self.catalogue:
                name, value = self.catalogue_response(step)
            elif self.foreign:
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

    def catalogue_response(self, step):
        if step == 0:
            return "read_span", {"span_id": self.span_ids[0]}
        unread = self.catalogue in {"unread", "unread_stalled"}
        if self.catalogue == "unread" and step == 2:
            return "read_span", {"span_id": self.span_ids[1]}
        value = self.draft(2 if unread else 1)
        if step == 1:
            value["source_screenings"].append({"source_id": self.catalogue_source, "basis": "catalog",
                "judgment": "excluded", "span_ids": [], "reason": "Fulltext is unavailable in this task."})
            if self.catalogue == "foreign":
                value["source_screenings"].append({"source_id": "foreign-source", "basis": "catalog",
                    "judgment": "excluded", "span_ids": [], "reason": "Not an authorized source."})
            elif self.catalogue == "wrong_span":
                value["source_screenings"][0]["span_ids"] = [self.span_ids[1]]
            elif self.catalogue == "wrong_module":
                value["extraction_coverage"] = [{"source_id": self.documents[0].source_id,
                    "document_id": self.documents[1].document_id, "module_id": "bounded-method", "module_kind": "method",
                    "status": "extracted", "reason": "Wrong document fixture", "span_ids": [self.span_ids[0]],
                    "atom_keys": ["a"], "statement_keys": [], "relation_keys": []}]
            elif self.catalogue == "catalogue_read":
                value["source_screenings"][-1].update(basis="read_spans", judgment="relevant",
                                                     span_ids=[self.span_ids[0]])
        else:
            assert step <= 3, "Only the same task's explicit correction sequence is expected"
            value["text"] += " The unavailable scoped report remains an unresolved material limitation."
        return "ScienceDraft", value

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


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_worker_result"])
@pytest.mark.parametrize("scientific", [False, True], ids=["material-coverage", "X41"])
def test_unparsed_catalogue_screening_gets_same_task_feedback_and_replays(tmp_path, monkeypatch, boundary, scientific):
    fixture = SourceReadFixture(tmp_path, monkeypatch, catalogue="correct", scientific=scientific)
    task = fixture.task
    package = fixture.repo.package(task)
    assert fixture.catalogue_source not in package.source_ids
    assert any(source["source_id"] == fixture.catalogue_source and source["document_id"] is None
               for source in package.material_coverage["sources"])
    if scientific:
        from edara.framework.domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
        assert package.scientific_coverage_contract == SCIENTIFIC_COVERAGE_CONTRACT
    cut = []

    def fault(point, identity):
        if boundary == "after_response_saved" and point == boundary and not cut and identity == task.task_id + "/worker/1":
            cut.append(identity)
            raise RuntimeError("catalogue feedback interruption")

    async def hook(point, identity):
        if boundary == "after_worker_result" and point == boundary and not cut:
            cut.append(identity)
            raise RuntimeError("catalogue feedback interruption")

    fixture.calls.fault = fault
    if boundary:
        with pytest.raises(RuntimeError, match="catalogue feedback interruption"):
            fixture.execute(hook)
        sent = len(fixture.sent)
        fixture.reopen()
        fixture.execute()
        if boundary == "after_worker_result":
            assert len(fixture.sent) == sent
    else:
        fixture.execute()
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded" and fixture.worker_step == 3
    assert any("Author source_screenings require a parsed source" in message.content
               and fixture.catalogue_source in message.content for message in fixture.feedback_messages)
    assert all(context.get("source_read_feedback") is None for context in fixture.worker_contexts)
    assert any("author_screening_scope" in json.dumps(prepared.body) for prepared in fixture.sent)
    assert {read.span_id for read in fixture.repo.science_reads(task.task_id)} == {fixture.span_ids[0]}
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert len([row for row in rows if row["kind"] == "model"]) == 3
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and not row["reserved_microusd"] for row in rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == fixture.before_worker_spent + 140 * len(rows)
    original = fixture.calls.ledger.row(task.task_id + "/worker/1")["response"]
    assert fixture.catalogue_source in json.dumps(original)
    if scientific:
        from edara.framework.storage.science_submission import extraction_modules, verify_extraction_module
        assert all(context["package"]["scientific_coverage_contract"] == SCIENTIFIC_COVERAGE_CONTRACT
                   for context in fixture.worker_contexts)
        assert original["data"]["tool_calls"][0]["args"]["extraction_coverage"]
        with fixture.repo.workspace.connection() as db:
            modules = extraction_modules(fixture.repo, db, task.target_id)
            for module in modules:
                assert verify_extraction_module(fixture.repo, db, module) == module
            assert len(modules) == len(package.document_ids)
            assert sum(module["status"] == "extracted" for module in modules) == 1
            assert all(module["source_id"] != fixture.catalogue_source for module in modules)
    with fixture.repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()
        assert not db.execute("SELECT 1 FROM science_artifacts WHERE run_id=? AND json_extract(data,'$.source_id')=?",
                              (fixture.repo.run_id, fixture.catalogue_source)).fetchone()
    before, sent = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == before and len(fixture.sent) == sent


@pytest.mark.parametrize("defect", ["foreign", "wrong_span", "wrong_module", "catalogue_read"])
def test_catalogue_feedback_does_not_hide_mixed_scope_violations(tmp_path, monkeypatch, defect):
    fixture = SourceReadFixture(tmp_path, monkeypatch, catalogue=defect)
    with pytest.raises(FrameworkError) as error:
        fixture.execute()
    assert error.value.code == "scope_violation"
    assert fixture.worker_step == 2 and fixture.repo.receipt(fixture.task.task_id) is None
    assert not fixture.feedback_messages


@pytest.mark.parametrize("stalled", [False, True])
def test_catalogue_correction_preserves_real_source_read_obligations(tmp_path, monkeypatch, stalled):
    fixture = SourceReadFixture(tmp_path, monkeypatch, catalogue="unread_stalled" if stalled else "unread")
    if stalled:
        with pytest.raises(FrameworkError, match="no new actual readings") as error:
            fixture.execute()
        assert error.value.code == "unread_source" and fixture.worker_step == 3
        assert fixture.repo.receipt(fixture.task.task_id) is None
    else:
        fixture.execute()
        assert fixture.repo.receipt(fixture.task.task_id).status == "recorded" and fixture.worker_step == 4
        assert fixture.span_ids[1] in {read.span_id for read in fixture.repo.science_reads(fixture.task.task_id)}
    assert fixture.span_ids[1] in fixture.worker_contexts[2]["source_read_feedback"]


def test_catalogue_feedback_does_not_reject_a_later_authorized_parsed_document(tmp_path, monkeypatch):
    from edara.framework.runtime.science import _catalog_screening_ids, _source_read_problem
    from edara.framework.domain.science import ScienceDraft
    fixture = SourceReadFixture(tmp_path, monkeypatch)
    document = fixture.documents[0]
    package = fixture.repo.package(fixture.task)
    old_coverage = deepcopy(package.material_coverage)
    for item in old_coverage["sources"]:
        if item["source_id"] == document.source_id:
            item.update(document_id=None, parsed=False)
    # A frozen catalogue can predate an authorized fetch in the same task.
    package = package.model_copy(update={"material_coverage": old_coverage})
    draft = ScienceDraft(kind="extract", text="Catalogue choice for a now parsed source.",
        source_screenings=[{"source_id": document.source_id, "basis": "catalog", "judgment": "excluded",
                            "reason": "Different intervention", "span_ids": []}])
    assert not _catalog_screening_ids(fixture.task, package, draft, fixture.documents)
    assert _source_read_problem(fixture.task, fixture.repo, draft)[0] is None
