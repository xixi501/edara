"""Original ScienceDraft feedback, source mappings, submit and exact recovery."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json

import aiosqlite
import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
from edara.framework.domain.live import LiveRunConfig, RawModelResponse
from edara.framework.domain.science import ScienceDraft, ScienceResult, StatementDraft
from edara.framework.domain.science_output import draft_schema
from edara.framework.literature.parser import FixtureParser
from edara.framework.profiles.live import preview, settings
from edara.framework.providers import live
from edara.framework.providers.science_fake import visible
from edara.framework.runtime.control import control_graph
from edara.framework.runtime.science import acquisition_output, SourceReadFeedbackMiddleware
from edara.framework.runtime.task_graph import task_graph
from edara.framework.storage import live_repository
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.user_materials import prepare_user_materials
from edara.framework.storage.workspace import Workspace
from live_candidate_fixture import wire_messages
from test_extraction_module_coverage import setup, module, atom, read_required, submit, module_response
from test_live_execution import Clock
from test_live_profile import public_case, PARSER
from test_live_provider import config
from test_science_storage import authorize
from test_user_materials import Parser


class ModuleMappingFixture:
    def __init__(self, tmp_path, monkeypatch):
        case = public_case()
        frozen = LiveRunConfig.model_validate(preview(case, config().models, PARSER, material_protocol={
            "initial_materials": "user_provided", "supplemental_search": False,
            "required_reference_ids": [row["reference_id"] for row in case["references"]]})["config"])
        frozen = frozen.model_copy(update={"scientific_coverage_contract": SCIENTIFIC_COVERAGE_CONTRACT})
        monkeypatch.setattr(live_repository, "validate_live_configuration",
            lambda cfg, parser: {"status": "ready", "settings": settings(cfg, parser)})
        self.clock = Clock()
        workspace = Workspace.create(tmp_path / "workspace", clock=self.clock, mode="live")
        self.repo = live_repository.create_live_run(workspace, "module-feedback", frozen, PARSER)
        papers, titles = [], {}
        for index, reference in enumerate(case["references"]):
            raw = ("%PDF-1.7\n" + reference["title"] + "\n%%EOF").encode()
            path = tmp_path / f"paper-{index}.pdf"
            path.write_bytes(raw)
            checksum = hashlib.sha256(raw).hexdigest()
            titles[checksum] = reference["title"]
            papers.append({**reference, "path": str(path), "expected_sha256": checksum})
        assert prepare_user_materials(self.repo, {"documents": papers}, Parser(titles))["status"] == "ready"
        monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **_: FixtureParser({}))
        self.calls, self.sent, self.feedback, self.second_reads = AsyncCalls(self.repo), [], [], []
        self.phase, self.step = "initial", 0
        monkeypatch.setattr(live, "send_raw", self.send)
        self.task = self.dispatch()
        self.documents = list(self.repo.documents(self.task))
        self.spans = [doc.spans[0].span_id for doc in self.documents]
        self.execute()
        self.originals = deepcopy(self.repo.inspect("artifact"))
        self.old_ids = {item["data"]["key"]: item["artifact_id"] for item in self.originals}
        self.phase, self.step = "mapping", 0
        self.task = self.dispatch()
        self.before = self.calls.ledger.summary()["spent_microusd"]

    def declaration(self, index, identity, *, status="extracted", spans=None, **fields):
        document = self.documents[index]
        return {"source_id": document.source_id, "document_id": document.document_id,
            "module_id": identity, "module_kind": "method", "status": status,
            "reason": "This exact source module is scoped by the offline fixture's task.",
            "span_ids": [self.spans[index]] if spans is None else spans, **fields}

    def first_draft(self):
        return {"kind": "extract", "text": "Two existing objects remain source-bound; additional modules stay open.",
            "atoms": [{"key": f"old-{index}", "mechanism": f"The source {index} states its bounded method.",
                "conditions": ["C"], "effect": "Its author reports a bounded result.", "span_ids": [self.spans[index]]}
                for index in (0, 1)],
            "extraction_coverage": [
                self.declaration(0, "initial-0", atom_keys=["old-0"]),
                self.declaration(1, "initial-1", atom_keys=["old-1"]),
                self.declaration(0, "additional-0", status="pending", spans=[]),
                self.declaration(1, "additional-1", status="pending", spans=[]),
                *[self.declaration(index, f"out-of-scope-{index}", status="excluded", spans=[])
                  for index in (2, 3, 4)]]}

    def mapping_draft(self, wrong):
        mappings = {"artifact_ids": [self.old_ids["old-1"]], "atom_keys": ["new-b"],
                    "statement_keys": ["claim-b"], "relation_keys": ["relation-b"]}
        first = self.declaration(0, "additional-0", artifact_ids=[self.old_ids["old-0"]])
        second = self.declaration(1, "additional-1", status="pending" if wrong else "extracted")
        target = first if wrong else second
        for key, value in mappings.items():
            target[key] = target.get(key, []) + value
        return {"kind": "extract", "text": "A new explicit mechanism and claim retain their precise source and original objects.",
            "atoms": [{"key": "new-b", "mechanism": "An independently discussable mechanism in source B.",
                "conditions": ["C"], "effect": "A bounded author-reported effect.", "span_ids": [self.spans[1]]}],
            "statements": [{"key": "claim-b", "statement": "The effect is limited to condition C.",
                "conditions": ["C"], "span_ids": [self.spans[1]]}],
            "relations": [{"key": "relation-b", "atom_key": "new-b", "statement_key": "claim-b",
                "relation": "bounds", "reason": "The same source limits the proposed effect.", "conditions": ["C"]}],
            "extraction_coverage": [first, second]}

    async def send(self, prepared, profile):
        self.sent.append(prepared)
        self.clock.advance()
        messages = wire_messages(prepared.body["messages"])
        if any(tool["function"]["name"] == "DecisionDraft" for tool in prepared.body["tools"]):
            name, value = "DecisionDraft", {"action": "dispatch", "role": "evidence", "work_kind": "extract",
                "targets": ["method"], "reason": "Map exact source modules without regenerating existing objects."}
        else:
            _, context, _ = visible(messages)
            assert context["package"]["scientific_coverage_contract"] == SCIENTIFIC_COVERAGE_CONTRACT
            if self.phase == "initial":
                name, value = (("read_span", {"span_id": self.spans[self.step]}) if self.step < 2 else
                               ("ScienceDraft", self.first_draft()))
            else:
                assert self.step < 2, "A module correction must finish in its original task and budget"
                assert context.get("source_read_feedback") is None
                self.second_reads.append(tuple(self.repo.science_reads(self.task.task_id)))
                self.feedback.extend(message for message in messages if isinstance(message, ToolMessage)
                    and message.name == "ScienceDraft" and "not submitted" in str(message.content))
                name, value = "ScienceDraft", self.mapping_draft(self.step == 0)
                if self.step == 0:
                    self.bad_draft = deepcopy(value)
            self.step += 1
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": f"module-call-{len(self.sent)}",
            "type": "function", "function": {"name": name, "arguments": json.dumps(value)}}]}
        body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    def dispatch(self):
        async def noop(*_):
            pass

        async def execute():
            with self.repo.workspace.connection() as db:
                ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (self.repo.run_id,)).fetchone()[0]
            async with AsyncSqliteSaver.from_conn_string(str(self.repo.root / "checkpoints.sqlite")) as saver:
                return await control_graph(self.repo, self.calls, saver, noop).ainvoke({"round_index": ordinal},
                    {"configurable": {"thread_id": f"{self.repo.run_id}/control/{ordinal}"}}, durability="sync")
        return self.repo.task(asyncio.run(execute())["decision"]["task_ids"][0])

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
                return await app.ainvoke(None if snapshot.values else {"task_id": self.task.task_id}, config, durability="sync")
        return asyncio.run(execute())

    def reopen(self):
        self.repo = Workspace(self.repo.workspace.root, clock=self.clock).run(self.repo.run_id)
        self.calls = AsyncCalls(self.repo)

    def facts(self):
        with self.repo.workspace.connection() as db:
            tables = {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                      for table in ("consumption", "scopes", "science_reads", "failures")}
        return self.calls.rows(), self.calls.ledger.summary(), tables


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_worker_result"])
def test_live_module_mapping_feedback_corrects_in_original_task_then_submits_and_recovers(tmp_path, monkeypatch, boundary):
    fixture = ModuleMappingFixture(tmp_path, monkeypatch)
    task = fixture.task
    cuts = []

    def fault(point, identity):
        if boundary == "after_response_saved" and point == boundary and identity == task.task_id + "/worker/0" and not cuts:
            cuts.append(identity)
            raise RuntimeError("module feedback interruption")

    async def hook(point, identity):
        if boundary == "after_worker_result" and point == boundary and not cuts:
            cuts.append(identity)
            raise RuntimeError("module feedback interruption")

    fixture.calls.fault = fault
    if boundary:
        with pytest.raises(RuntimeError, match="module feedback interruption"):
            fixture.execute(hook)
        assert fixture.repo.receipt(task.task_id) is None
        sent_at_cut = len(fixture.sent)
        fixture.reopen()
        fixture.execute()
        if boundary == "after_worker_result":
            assert len(fixture.sent) == sent_at_cut
    else:
        fixture.execute()
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded" and fixture.step == 2
    assert fixture.feedback
    feedback = str(fixture.feedback[-1].content)
    for field in ("atom_keys.0", "statement_keys.0", "relation_keys.0", "artifact_ids.1"):
        assert f"extraction_coverage.0.{field}" in feedback
    assert fixture.old_ids["old-1"] in feedback and fixture.spans[1] in feedback
    assert fixture.second_reads[0] == fixture.second_reads[1] == fixture.repo.science_reads(task.task_id)
    artifacts = fixture.repo.inspect("artifact")
    assert len(artifacts) == 5 and all(original in artifacts for original in fixture.originals)
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert {row["operation_id"] for row in rows} == {task.task_id + "/worker/0", task.task_id + "/worker/1"}
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == fixture.before + 280
    failed = next(row for row in rows if row["operation_id"].endswith("/worker/0"))
    assert failed["response"]["data"]["tool_calls"][0]["args"] == fixture.bad_draft
    assert all(row["consumed_by"] == (receipt.commit_id,) for row in rows)
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM science_commits WHERE task_id=?", (task.task_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM failures WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
    before, sent = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == before and len(fixture.sent) == sent


def test_module_mapping_diagnostics_are_shared_with_submit_without_fake_read_progress(tmp_path):
    repo, source, document = setup(tmp_path)
    first = authorize(repo, "extract")
    read_required(repo, first, document.spans[0].span_id)
    submit(repo, first, ScienceDraft(kind="extract", text="Keep the next module outstanding.", atoms=(atom(document),),
        extraction_coverage=(module(source, document, atom_keys=("a",)),
            module(source, document, identity="measured-effect", status="pending", span_ids=()))))
    original = repo.inspect("artifact")[0]
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[1].span_id)
    draft = ScienceDraft(kind="extract", text="A deliberately misbound module remains an unsubmitted original response.",
        statements=(StatementDraft(key="s", statement="A source-bound claim.", conditions=("C",),
            span_ids=(document.spans[0].span_id,)),),
        extraction_coverage=(module(source, document, identity="measured-effect", span_ids=(document.spans[1].span_id,),
            statement_keys=("s",), artifact_ids=(original["artifact_id"],)),))
    strategy = acquisition_output(task, repo, draft_schema("extract", scientific_coverage=True))
    with pytest.raises(ValidationError) as error:
        strategy.schema.model_validate(draft.model_dump(mode="json"))
    feedback = strategy.handle_errors(error.value)
    for path in ("extraction_coverage.0.statement_keys.0", "extraction_coverage.0.artifact_ids.0"):
        assert path in feedback
    from langchain_core.messages import AIMessage
    message = AIMessage(content="", tool_calls=[{"name": "ScienceDraft", "id": "mapping", "args": draft.model_dump(mode="json")}])
    state = {"messages": [message], "source_read_feedback_reads": [read.span_id for read in repo.science_reads(task.task_id)]}
    assert asyncio.run(SourceReadFeedbackMiddleware(task, repo).aafter_model(state, None)) == {"source_read_feedback": None}
    call = module_response(repo, task, "bad-mapping", draft)
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    with pytest.raises(FrameworkError) as submission:
        repo.submit(task, result)
    assert submission.value.code == "invalid_model_output"
    assert "extraction_coverage.0.artifact_ids.0" in str(submission.value)
    assert repo.inspect("artifact") == [original] and repo.receipt(task.task_id) is None
    assert ResourceLedger(repo).row(call)["phase"] == "received"


@pytest.mark.parametrize("defect", ["foreign_artifact", "foreign_source", "foreign_module_citation"])
def test_module_feedback_does_not_hide_authorization_errors(tmp_path, defect):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    declaration = module(source, document, atom_keys=("a",))
    proposed = atom(document)
    if defect == "foreign_artifact":
        declaration = declaration.model_copy(update={"artifact_ids": ("outside-frozen-package",)})
    elif defect == "foreign_module_citation":
        declaration = declaration.model_copy(update={"span_ids": ("outside-frozen-document",)})
    else:
        proposed = proposed.model_copy(update={"span_ids": ("outside-frozen-documents",)})
    draft = ScienceDraft(kind="extract", text="Out-of-scope references must remain hard failures.",
        atoms=(proposed,), extraction_coverage=(declaration,))
    strategy = acquisition_output(task, repo, draft_schema("extract", scientific_coverage=True))
    with pytest.raises(FrameworkError) as error:
        strategy.schema.model_validate(draft.model_dump(mode="json"))
    assert error.value.code == ("unbound_artifact" if defect == "foreign_artifact" else "scope_violation")

