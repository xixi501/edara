"""Compatibility plans inspect committed native evidence without importing it."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.continuation_compatibility import (
    current_runtime_identity, current_source_manifest, plan_continuation)
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import dump
from live_candidate_fixture import LiveCandidateFixture


@pytest.fixture
def source(tmp_path, monkeypatch, request):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    if getattr(request, "param", None) == "format_repair":
        import base64
        from edara.framework.domain.live import RawModelResponse
        from edara.framework.providers import live
        original_send, original_draft, corrected = fixture.send, [], []

        async def repairing_send(prepared, profile):
            is_repair = any("Bounded format correction is authorized" in (message.get("content") or "")
                for message in prepared.body["messages"] if message["role"] == "user")
            if is_repair:
                fixture.clock.advance(); fixture.sent.append(prepared)
                value = deepcopy(original_draft[0])
                value["kind"] = "REVIEW" if not corrected else "review"
                corrected.append(value)
                message = {"role": "assistant", "content": None, "tool_calls": [{"id": "repair-" + str(len(corrected)),
                    "type": "function", "function": {"name": "ScienceDraft", "arguments": json.dumps(value)}}]}
                body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": message}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
                return RawModelResponse(status_code=200, headers={"content-type": "application/json"},
                    body_base64=base64.b64encode(json.dumps(body).encode()).decode(), request_fingerprint=prepared.request_fingerprint)
            response = await original_send(prepared, profile)
            body = json.loads(base64.b64decode(response.body_base64))
            for call in body["choices"][0]["message"].get("tool_calls", ()):
                if call["function"]["name"] != "ScienceDraft":
                    continue
                value = json.loads(call["function"]["arguments"])
                if value["kind"] == "review" and not original_draft:
                    original_draft.append(deepcopy(value))
                    value["kind"] = "REVIEW"
                    call["function"]["arguments"] = json.dumps(value)
                    return response.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
            return response

        monkeypatch.setattr(live, "send_raw", repairing_send)
    for kind in ("acquire", "extract", "review"):
        fixture.execute(fixture.dispatch(kind))
    repo = fixture.repo
    repo.pause(True)
    with repo.workspace.connection() as db:
        parser = json.loads(db.execute("SELECT data FROM documents WHERE run_id=?", (repo.run_id,)).fetchone()[0])["parser"]
        original_version = repo._info(db)["source_version"]
    manifest, runtime = current_source_manifest(), current_runtime_identity()
    inputs = {"target_config": fixture.config.model_dump(mode="json"), "target_parser": parser, "target_sources": [],
        "source_identity": {"predecessor_source_version": original_version,
            "old_files": manifest, "new_files": deepcopy(manifest), "old_runtime": runtime, "new_runtime": deepcopy(runtime)},
        "changes": []}
    return fixture, inputs


def plan(source, inputs=None):
    fixture, original = source
    with fixture.repo.workspace.connection() as db:
        db.execute("BEGIN")
        before = db.total_changes
        result = plan_continuation(fixture.repo, db, **(inputs or original))
        assert db.total_changes == before
        return result


def changed(source, path, affects):
    inputs = deepcopy(source[1])
    original = inputs["source_identity"]["new_files"][path]
    old = "0" * 64 if original != "0" * 64 else "1" * 64
    inputs["source_identity"]["old_files"][path] = old
    inputs["changes"] = [{"path": path, "before_sha256": old, "after_sha256": original,
        "affects": affects, "reason": "Explicit offline compatibility-impact fixture"}]
    return inputs


def test_native_committed_source_stage_is_retained_with_exact_readonly_proof(source):
    fixture, _ = source
    before = fixture.calls.rows(), len(fixture.sent)
    result = plan(source)
    assert result["documents"] and result["artifacts"] and result["reviews"]
    assert all(row["status"] == "retained" for group in ("documents", "artifacts", "reviews", "gaps") for row in result[group])
    assert all(row["verdict"] == "accepted" and row["eligible"] for row in result["reviews"])
    assert {row["table"] for row in result["provenance_rows"]} >= {
        "science_reads", "tasks", "packages", "commits", "science_commits", "operations", "consumption"}
    assert {row["kind"] for row in result["blobs"]} == {"json", "binary"}
    assert result["plan_sha256"] == digest({key: value for key, value in result.items() if key != "plan_sha256"})
    assert plan(source) == result
    assert (fixture.calls.rows(), len(fixture.sent)) == before


def test_explicit_review_rule_change_invalidates_review_but_not_original_artifacts(source):
    result = plan(source, changed(source, "edara/framework/storage/review_diagnostics.py", ["source_review"]))
    assert all(row["status"] == "retained" for row in result["artifacts"])
    assert all(row["status"] == "invalidated" and not row["eligible"] and row["verdict"] == "accepted"
        for row in result["reviews"])


def test_statement_change_propagates_to_relations_and_their_reviews(source):
    result = plan(source, changed(source, "edara/framework/domain/science.py", ["statement"]))
    stages = {row["original_id"]: row for row in result["artifacts"]}
    assert all(row["status"] == "retained" for row in stages.values() if row["stage"] == "atom")
    assert all(row["status"] == "invalidated" for row in stages.values() if row["stage"] in {"statement", "relation"})
    assert all(row["status"] == stages[row["dependencies"][0]]["status"] for row in result["reviews"])


@pytest.mark.parametrize("defect", ["omitted", "wrong_hash", "duplicate", "empty_validator", "wrong_current_manifest", "runtime_omitted"])
def test_unbound_or_scientifically_empty_compatibility_declarations_are_rejected(source, defect):
    inputs = changed(source, "edara/framework/domain/science.py", ["source_review"])
    if defect == "omitted": inputs["changes"] = []
    elif defect == "wrong_hash": inputs["changes"][0]["before_sha256"] = "2" * 64
    elif defect == "duplicate": inputs["changes"] *= 2
    elif defect == "empty_validator": inputs["changes"][0]["affects"] = []
    elif defect == "wrong_current_manifest":
        inputs["source_identity"]["new_files"]["edara/framework/domain/science.py"] = "3" * 64
        inputs["changes"][0]["after_sha256"] = "3" * 64
    else: inputs["source_identity"]["old_runtime"]["python"] = [3, 11, 0]
    with pytest.raises(FrameworkError) as error:
        plan(source, inputs)
    assert error.value.code in {"invalid_continuation_changes", "continuation_source_mismatch"}


def test_parser_change_invalidates_its_document_dependency_closure(source):
    inputs = deepcopy(source[1])
    inputs["target_parser"]["version"] += "-changed"
    result = plan(source, inputs)
    assert all(row["status"] == "invalidated" for group in ("documents", "artifacts", "reviews") for row in result[group])


@pytest.mark.parametrize("defect", ["read_hash", "review_reason", "artifact_text", "receipt_identity", "blob"])
def test_corrupt_original_scientific_provenance_is_rejected_not_regenerated(source, defect):
    repo = source[0].repo
    with repo.workspace.transaction() as db:
        if defect == "read_hash":
            row = db.execute("SELECT s.* FROM science_reads s JOIN tasks t USING(run_id,task_id) WHERE s.run_id=? "
                "AND json_extract(t.data,'$.work_kind')='extract' ORDER BY s.rowid LIMIT 1", (repo.run_id,)).fetchone()
            body = json.loads(row["data"]); body["text_sha256"] = "0" * 64
            db.execute("UPDATE science_reads SET data=? WHERE run_id=? AND task_id=? AND span_id=?",
                (dump(body), repo.run_id, row["task_id"], row["span_id"]))
        elif defect == "review_reason":
            row = db.execute("SELECT * FROM science_reviews WHERE run_id=? LIMIT 1", (repo.run_id,)).fetchone()
            body = json.loads(row["data"]); body["reason"] = "Different unsaved scientific judgment"
            db.execute("UPDATE science_reviews SET data=? WHERE run_id=? AND review_id=?", (dump(body), repo.run_id, row["review_id"]))
        elif defect == "artifact_text":
            row = db.execute("SELECT * FROM science_artifacts WHERE run_id=? AND kind='atom' LIMIT 1", (repo.run_id,)).fetchone()
            body = json.loads(row["data"]); body["data"]["mechanism"] = "A different unsaved mechanism"
            db.execute("UPDATE science_artifacts SET data=? WHERE run_id=? AND artifact_id=?", (dump(body), repo.run_id, row["artifact_id"]))
        elif defect == "receipt_identity":
            row = db.execute("SELECT c.* FROM commits c JOIN tasks t USING(run_id,task_id) WHERE c.run_id=? AND json_extract(t.data,'$.work_kind')='extract'", (repo.run_id,)).fetchone()
            body = json.loads(row["data"]); body["task_id"] = repo.root_task().task_id
            db.execute("UPDATE commits SET data=? WHERE run_id=? AND commit_id=?", (dump(body), repo.run_id, row["commit_id"]))
        else:
            row = db.execute("SELECT data FROM documents WHERE run_id=? LIMIT 1", (repo.run_id,)).fetchone()
            reference = json.loads(row[0])["text"]
            (repo.root / "blobs" / (reference["sha256"] + ".json")).write_bytes(b'"corrupted"\n')
    with pytest.raises(FrameworkError) as error:
        plan(source)
    assert error.value.code in {"corrupt_continuation_state", "corrupt_state"}


def test_unsubmitted_work_is_listed_without_becoming_scientific_progress(source):
    fixture, _ = source
    fixture.repo.pause(False)
    pending = fixture.dispatch("synthesize")
    fixture.repo.pause(True)
    result = plan(source)
    item = next(item for item in result["unsubmitted_tasks"] if item["task_id"] == pending.task_id)
    assert item["status"] == "not_inherited" and item["receipt_status"] is None
    assert not any(item["stage"] == "anchor" for item in result["artifacts"])


def test_committed_synthesis_continues_without_restarting_source_extraction(source):
    fixture, _ = source
    fixture.repo.pause(False)
    fixture.execute(fixture.dispatch("synthesize"))
    fixture.repo.pause(True)
    before = fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary()
    result = plan(source)
    assert any(item["stage"] == "anchor" and item["status"] == "retained" for item in result["artifacts"])
    assert all(item["status"] == "retained" for item in result["artifacts"])
    assert (fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary()) == before


@pytest.mark.parametrize("path", ["edara/framework/context/builder.py", "edara/framework/storage/material_coverage.py",
    "edara/framework/storage/science_submission.py", "edara/framework/storage/science_sources.py"])
def test_audited_provenance_only_change_still_rechecks_existing_scientific_facts(source, path):
    inputs = changed(source, path, ["eligibility"])
    inputs["changes"][0]["reason"] = "Add inherited provenance and historical read directories; scientific schemas and independent read Gates are unchanged."
    result = plan(source, inputs)
    assert all(row["eligible"] for row in result["reviews"])
    inputs["changes"][0]["affects"] = []
    with pytest.raises(FrameworkError) as error:
        plan(source, inputs)
    assert error.value.code == "invalid_continuation_changes"


def provided_source(tmp_path, *, verdict="accepted"):
    """Native import/submit/decide path with literal fake PDFs and no network."""
    import hashlib
    from types import SimpleNamespace
    from edara.framework.domain.live import LiveRunConfig
    from edara.framework.domain.coverage import SourceScreening
    from edara.framework.domain.science import AtomDraft, StatementDraft, RelationDraft, ReviewItem, ScienceDraft
    from edara.framework.profiles.live import preview
    from edara.framework.storage.proposal_repository import create_proposal_run
    from edara.framework.storage.user_materials import prepare_user_materials, _inputs
    from edara.framework.storage.fulltexts import configure
    from edara.framework.storage.workspace import Workspace
    from edara.framework.storage.async_calls import AsyncCalls
    from test_live_profile import public_case, PARSER
    from test_live_provider import config as model_config
    from test_user_materials import Parser
    from test_science_storage import authorize, finish

    public = public_case()
    ready = preview(public, model_config().models, PARSER, material_protocol={"initial_materials": "user_provided",
        "supplemental_search": True, "required_reference_ids": [row["reference_id"] for row in public["references"]]})
    # This manually recorded Policy fixture uses the supported original full
    # observation contract. Native memory/Policy paths are covered separately.
    config = LiveRunConfig.model_validate(ready["config"]).model_copy(update={"memory_contract": None})
    ready["settings"].pop("memory_contract", None)
    workspace = Workspace.create(tmp_path / "provided")
    workspace.create_campaign("provided", 100000)
    workspace.configure_account("fake")
    repo = create_proposal_run(workspace, "offline_continuation", "provided", settings=ready["settings"])
    configure(workspace, "provided", 100, 10)
    papers, titles = [], {}
    for item in public["references"]:
        raw = ("%PDF-1.7\n" + item["title"] + "\n%%EOF").encode()
        sha = hashlib.sha256(raw).hexdigest()
        path = tmp_path / (item["reference_id"] + ".pdf")
        path.write_bytes(raw); titles[sha] = item["title"]
        papers.append({**item, "path": str(path), "expected_sha256": sha})
    manifest = {"schema_version": "edara.user-papers/v1", "documents": papers}
    prepare_user_materials(repo, manifest, Parser(titles))
    task = authorize(repo, "extract")
    documents = repo.documents(task)
    for doc in documents:
        repo.read_span(task, doc.spans[0].span_id)
    first = documents[0].spans[0].span_id
    draft = ScienceDraft(kind="extract", text="Source-bound separate mechanism and observation.",
        source_screenings=tuple(SourceScreening(source_id=doc.source_id, judgment="relevant", reason="Read the bounded source.",
            span_ids=(doc.spans[0].span_id,)) for doc in documents),
        atoms=(AtomDraft(key="a", mechanism="A bounded mechanism", conditions=("C",), effect="Measured effect", span_ids=(first,)),),
        statements=(StatementDraft(key="s", statement="A bounded observation", conditions=("C",), span_ids=(first,)),),
        relations=(RelationDraft(key="r", atom_key="a", statement_key="s", relation="supports", reason="Source reports this link"),))
    finish(repo, task, draft)
    reviewer = authorize(repo, "review")
    package = repo.package(reviewer)
    for span in package.required_span_ids:
        repo.read_span(reviewer, span)
    with workspace.connection() as db:
        judgments = tuple(ReviewItem(artifact_id=identity, verdict=verdict,
            reason="Independent source-faithfulness judgment with retained limitations.",
            span_ids=tuple(sorted(repo._artifact_spans(db, identity)))) for identity in package.review_artifact_ids)
    finish(repo, reviewer, ScienceDraft(kind="review", text="Independent source review", reviews=judgments))
    repo.pause(True)
    source_rows, _, errors = _inputs(manifest, config)
    assert not errors
    with workspace.connection() as db:
        version = repo._info(db)["source_version"]
    files, runtime = current_source_manifest(), current_runtime_identity()
    inputs = {"target_config": config.model_dump(mode="json"), "target_parser": documents[0].parser.model_dump(mode="json"),
        "target_sources": source_rows, "source_identity": {"predecessor_source_version": version,
            "old_files": files, "new_files": deepcopy(files), "old_runtime": runtime, "new_runtime": deepcopy(runtime)}, "changes": []}
    return SimpleNamespace(repo=repo, calls=AsyncCalls(repo), sent=[]), inputs


def test_provided_pdf_bindings_screenings_and_negative_review_remain_exact(tmp_path):
    source = provided_source(tmp_path, verdict="insufficient")
    result = plan(source)
    assert len(result["documents"]) == 5
    assert result["counts"]["screening"]["retained"] == 5
    assert all(item["verdict"] == "insufficient" and item["eligible"] for item in result["reviews"])
    assert any(item["dependencies"] for item in result["gaps"])
    changed_inputs = deepcopy(source[1])
    changed_inputs["target_sources"][0]["content_sha256"] = "0" * 64
    invalid = plan(source, changed_inputs)
    assert sum(item["status"] == "invalidated" for item in invalid["documents"]) == 1
    assert len(invalid["gaps"]) == len(result["gaps"])


@pytest.mark.parametrize("source", ["format_repair"], indirect=True)
def test_multiformat_review_retains_exact_consumption_and_detects_changed_attempt_binding(source):
    fixture, _ = source
    repo = fixture.repo
    with repo.workspace.connection() as db:
        repair = dict(db.execute("SELECT * FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone())
        data = json.loads(repair["data"])
        assert [item["code"] for item in data["attempts"]] == ["invalid_model_output", "accepted"]
        owned = {row[0] for row in db.execute("SELECT operation_id FROM operations WHERE run_id=? AND task_id=? AND phase='received'",
            (repo.run_id, repair["task_id"]))}
        consumed = {row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE run_id=? AND owner_id=?",
            (repo.run_id, repair["task_id"] + ":result"))}
        assert consumed == owned
        assert {repair["original_operation_id"], *(item["operation_id"] for item in data["attempts"])} <= consumed
    before = fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary()
    result = plan(source)
    assert all(row["status"] == "retained" for row in result["reviews"])
    assert any(row["table"] == "format_repairs" and row["key"]["task_id"] == repair["task_id"] for row in result["provenance_rows"])
    assert (fixture.calls.rows(), len(fixture.sent), fixture.calls.ledger.summary()) == before
    with repo.workspace.transaction() as db:
        data["attempts"][-1]["operation_id"] = data["attempts"][0]["operation_id"]
        db.execute("UPDATE format_repairs SET data=? WHERE run_id=? AND task_id=?", (dump(data), repo.run_id, repair["task_id"]))
    with pytest.raises(FrameworkError) as error:
        plan(source)
    assert error.value.code == "corrupt_continuation_state"
