"""Module extraction preserves exact provenance and the existing work frontier."""
from copy import deepcopy
import json

import pytest
from langchain_core.messages import HumanMessage, messages_to_dict

from edara.framework.context.builder import context_package
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import ExtractionModuleCoverage, SCIENTIFIC_COVERAGE_CONTRACT
from edara.framework.domain.science import AtomDraft, ScienceDraft, ScienceResult, StatementDraft
from edara.framework.profiles.literature import profile
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_repository import create_science_run
from edara.framework.storage.science_submission import extraction_modules, verify_extraction_module
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import Workspace
from test_science_storage import add_document, authorize, finish, parsed, saved


def setup(tmp_path, *, uncertain=False, enabled=True):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("module-coverage", 100000)
    workspace.configure_account("fake")
    settings = profile("literature_supported")
    settings["question"] = "The topic is calibrated 3D language field modeling."
    if enabled:
        settings["scientific_coverage_contract"] = SCIENTIFIC_COVERAGE_CONTRACT
    repo = create_science_run(workspace, "literature_supported", "module-coverage", settings=settings)
    acquisition = authorize(repo, "acquire")
    source, document, _, _ = add_document(repo, acquisition, parse=parsed(uncertain=uncertain))
    finish(repo, acquisition)
    return repo, source, document


def module(source, document, *, identity="adaptive-selection", status="extracted", span_ids=None, **kwargs):
    return ExtractionModuleCoverage(source_id=source.source_id, document_id=document.document_id,
        module_id=identity, module_kind="method" if identity == "adaptive-selection" else "experiments",
        status=status, reason="The declared source module addresses the scoped scientific question.",
        span_ids=tuple(span_ids if span_ids is not None else (document.spans[0].span_id,)), **kwargs)


def atom(document, key="a"):
    return AtomDraft(key=key, mechanism="Method M uses adaptive selection.", conditions=("Condition C",),
        effect="Measure its effect under the reported condition", limitations=("One setting",),
        span_ids=(document.spans[0].span_id,))


def submit(repo, task, draft):
    call = module_response(repo, task, "module-result", draft)
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    return repo.submit(task, result), result, call


def module_response(repo, task, label, draft):
    # Store the logical simulation input as well as its response. Only reads
    # already performed by this fixture are delivered; an unread-source test
    # must not gain a read merely by constructing the submission request.
    package = repo.package(task)
    reads = {read.span_id for read in repo.science_reads(task.task_id)}
    readings = [{"ref": span.model_dump(mode="json"),
                 "text": repo.blobs.get(document.text)[span.start:span.end]}
                for document in repo.documents(task) for span in document.spans if span.span_id in reads]
    packet = {"kind": "task_package", "package": context_package(task, package).model_dump(mode="json"),
              "mandatory_spans": readings, "artifacts": repo.artifacts(task) if package.artifact_ids else []}
    return saved(repo, task, label, draft, request={"task": task.model_dump(mode="json"),
        "provider_mode": "fake", "messages": messages_to_dict([HumanMessage(content=json.dumps(packet))])})


def receipts(repo):
    with repo.workspace.connection() as db:
        return extraction_modules(repo, db, "method")


def read_required(repo, task, *extra):
    for span in set(repo.package(task).required_span_ids) | set(extra):
        repo.read_span(task, span)


def test_initial_gap_is_a_material_coverage_need_not_the_raw_topic(tmp_path):
    repo, _, _ = setup(tmp_path)
    with repo.workspace.connection() as db:
        question = json.loads(repo._question(db, "method")["data"])["question"]
        gap = repo._gaps(db, "method")[0]
    assert question == "The topic is calibrated 3D language field modeling."
    assert gap.needed_fact != question and "source-bound mechanisms" in gap.needed_fact
    assert "candidate-specific claims" in gap.needed_fact and gap.status == "open"


def test_author_module_receipt_retains_source_versions_exclusions_and_pending_work(tmp_path):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    package = repo.package(task)
    assert package.scientific_coverage_contract == SCIENTIFIC_COVERAGE_CONTRACT
    assert package.extraction_requirements[0].module_ids == ()
    read_required(repo, task, document.spans[0].span_id)
    declarations = (
        module(source, document, atom_keys=("a",)),
        module(source, document, identity="measured-effect", status="pending", span_ids=()),
        module(source, document, identity="unrelated-downstream-application", status="excluded"),
    )
    receipt, _, _ = submit(repo, task, ScienceDraft(kind="extract", text="Method extracted; experiment is still unread.",
        atoms=(atom(document),), extraction_coverage=declarations))
    records = {r["module_id"]: r for r in receipts(repo)}
    method = records["adaptive-selection"]
    assert method["raw_sha256"] == document.raw.sha256 and method["text_sha256"] == document.text.sha256
    assert method["source_revision"] == document.source_revision
    assert method["parser_sha256"] == digest(document.parser.model_dump(mode="json"))
    assert method["source_references"] == [document.spans[0].model_dump(mode="json")]
    assert method["author_task_id"] == task.task_id and method["receipt_id"] == receipt.commit_id
    assert method["coverage_sha256"] == digest({k: v for k, v in method.items() if k != "coverage_sha256"})
    assert method["artifact_ids"] == method["atom_ids"] and len(method["atom_ids"]) == 1
    assert records["unrelated-downstream-application"]["reason"] and records["unrelated-downstream-application"]["artifact_ids"] == []
    assert receipt.review_status == "not_reviewed" and not repo.inspect("review")
    assert len([item for item in receipt.items if item.key.startswith("module:")]) == 3
    view = repo.observe().research[0]
    assert view["unextracted_document_ids"] == [document.document_id]
    assert view["pending_extraction_modules"][0]["module_ids"] == ["measured-effect"]
    assert all(gap["status"] == "open" for gap in view["gaps"])


def test_incremental_module_reuses_existing_atom_without_regenerating_it_and_replays_once(tmp_path):
    repo, source, document = setup(tmp_path)
    first = authorize(repo, "extract")
    read_required(repo, first, document.spans[0].span_id)
    submit(repo, first, ScienceDraft(kind="extract", text="Preserve the outstanding measured-effect module.",
        atoms=(atom(document),), extraction_coverage=(module(source, document, atom_keys=("a",)),
            module(source, document, identity="measured-effect", status="pending", span_ids=()))))
    original_atom = next(a for a in repo.inspect("artifact") if a["kind"] == "atom")
    frozen_pending = next(r for r in receipts(repo) if r["module_id"] == "measured-effect")
    second = authorize(repo, "extract")
    package = repo.package(second)
    assert package.extraction_requirements[0].module_ids == ("measured-effect",)
    assert original_atom["artifact_id"] in package.artifact_ids
    read_required(repo, second, document.spans[1].span_id)
    statement = StatementDraft(key="measurement", statement="A measured effect is conditioned on C.",
        conditions=("Condition C",), span_ids=(document.spans[1].span_id,))
    receipt, result, call = submit(repo, second, ScienceDraft(kind="extract", text="The additional result module now has precise evidence.",
        statements=(statement,), extraction_coverage=(module(source, document, identity="measured-effect",
            span_ids=(document.spans[0].span_id, document.spans[1].span_id), statement_keys=("measurement",),
            artifact_ids=(original_atom["artifact_id"],)),)))
    artifacts, ledger = repo.inspect("artifact"), ResourceLedger(repo)
    assert len(artifacts) == 2 and next(a for a in artifacts if a["kind"] == "atom") == original_atom
    record = next(r for r in receipts(repo) if r["module_id"] == "measured-effect")
    assert record["atom_ids"] == [original_atom["artifact_id"]] and len(record["statement_ids"]) == 1
    with repo.workspace.connection() as db:
        assert verify_extraction_module(repo, db, frozen_pending) == frozen_pending
        assert verify_extraction_module(repo, db, record) == record
    assert not repo.observe().research[0]["unextracted_document_ids"]
    before = ledger.rows(), ledger.summary(), receipts(repo)
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    assert reopened.submit(reopened.task(second.task_id), result) == receipt
    assert (ledger.rows(), ledger.summary(), receipts(repo)) == before
    assert ledger.row(call)["consumed_by"] == (receipt.commit_id,)


@pytest.mark.parametrize("defect", ["unread", "wrong_source", "duplicate", "missing", "unknown_mapping", "unmapped_object", "uncertain"])
def test_bad_module_binding_rolls_back_objects_but_retains_original_paid_response(tmp_path, defect):
    repo, source, document = setup(tmp_path, uncertain=defect == "uncertain")
    task = authorize(repo, "extract")
    if defect != "unread":
        read_required(repo, task, document.spans[0].span_id)
    declaration = module(source, document, atom_keys=("missing" if defect == "unknown_mapping" else "a",))
    if defect == "wrong_source": declaration = declaration.model_copy(update={"source_id": "unassigned-source"})
    declarations = () if defect == "missing" else (declaration, declaration) if defect == "duplicate" else (declaration,)
    atoms = (atom(document), atom(document, "unmapped")) if defect == "unmapped_object" else (atom(document),)
    # Different content makes the second object genuinely distinct, so its
    # missing module mapping cannot hide behind immutable deduplication.
    if defect == "unmapped_object": atoms = (atoms[0], atoms[1].model_copy(update={"mechanism": "A distinct recorded mechanism"}))
    draft = ScienceDraft(kind="extract", text="Original failed module declaration is retained.", atoms=atoms,
        extraction_coverage=declarations)
    call = module_response(repo, task, "invalid-module", draft)
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    with pytest.raises(FrameworkError):
        repo.submit(task, result)
    assert not repo.inspect("artifact") and not receipts(repo) and repo.receipt(task.task_id) is None
    with repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM extraction_documents WHERE run_id=?", (repo.run_id,)).fetchone()
    operation = ResourceLedger(repo).row(call)
    assert operation["phase"] == "received" and operation["cost_microusd"] == 20 and not operation["consumed_by"]
    assert operation["response"]["data"]["content"] == draft.model_dump_json()


def test_parsing_limited_module_keeps_gap_without_repeated_extraction_offer(tmp_path):
    repo, source, document = setup(tmp_path, uncertain=True)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    submit(repo, task, ScienceDraft(kind="extract", text="Source provenance is uncertain; no scientific claim is extracted.",
        extraction_coverage=(module(source, document, status="parsing_limited"),)))
    record = receipts(repo)[0]
    assert record["source_references"][0]["uncertain"] is True and not record["artifact_ids"]
    observation = repo.observe()
    view = observation.research[0]
    assert not view["pending_extraction_modules"] and len(view["unresolved_extraction_modules"]) == 1
    assert not any(a.get("work_kind") == "extract" for a in repo.legal_actions(observation))
    assert any(gap["status"] == "open" for gap in view["gaps"])


def test_unchanged_pending_module_does_not_refresh_its_extraction_work(tmp_path):
    repo, source, document = setup(tmp_path)
    for _ in range(2):
        task = authorize(repo, "extract")
        read_required(repo, task, document.spans[0].span_id)
        submit(repo, task, ScienceDraft(kind="extract", text="No additional evidence became available.",
            extraction_coverage=(module(source, document, status="pending"),)))
    record = receipts(repo)[0]
    assert record["status"] == "pending" and not record["progressed"]
    assert not any(a.get("work_kind") == "extract" for a in repo.legal_actions(repo.observe()))
    assert repo.observe().research[0]["unresolved_extraction_modules"]


def test_module_receipt_and_objects_share_submission_rollback_then_idempotent_recovery(tmp_path, monkeypatch):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    draft = ScienceDraft(kind="extract", text="Atomic module receipt fixture.", atoms=(atom(document),),
        extraction_coverage=(module(source, document, atom_keys=("a",)),))
    call = module_response(repo, task, "atomic-module", draft)
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    consume = repo._consume
    monkeypatch.setattr(repo, "_consume", lambda *_: (_ for _ in ()).throw(RuntimeError("before consumption commit")))
    with pytest.raises(RuntimeError, match="consumption commit"):
        repo.submit(task, result)
    assert not receipts(repo) and not repo.inspect("artifact") and repo.receipt(task.task_id) is None
    paid = ResourceLedger(repo).summary()
    monkeypatch.setattr(repo, "_consume", consume)
    receipt = repo.submit(task, result)
    assert len(receipts(repo)) == len(repo.inspect("artifact")) == 1
    assert repo.submit(task, result) == receipt and ResourceLedger(repo).summary() == paid


def test_module_metadata_cannot_rewrite_the_saved_author_declaration(tmp_path):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    submit(repo, task, ScienceDraft(kind="extract", text="Immutable author declaration.", atoms=(atom(document),),
        extraction_coverage=(module(source, document, atom_keys=("a",)),)))
    original = receipts(repo)[0]
    changed = deepcopy(original)
    changed["reason"] = "A replacement judgment that was never submitted by the original author."
    changed["coverage_sha256"] = digest({key: value for key, value in changed.items() if key != "coverage_sha256"})
    with repo.workspace.transaction() as db:
        key = "extraction-coverage:" + task.task_id
        envelope = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0])
        envelope["modules"] = [changed]
        db.execute("UPDATE metadata SET value=? WHERE key=?", (json.dumps(envelope), key))
    with repo.workspace.connection() as db:
        with pytest.raises(FrameworkError, match="original committed coverage binding"):
            verify_extraction_module(repo, db, changed)


def test_module_mapping_cannot_be_swapped_with_another_read_source_object(tmp_path):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    alternative = atom(document, "b").model_copy(update={
        "mechanism": "A distinct proposed interpretation still requiring independent source review."})
    submit(repo, task, ScienceDraft(kind="extract", text="Both interpretations are explicit and independently reviewable.",
        atoms=(atom(document), alternative), extraction_coverage=(module(source, document, atom_keys=("a",)),
            module(source, document, identity="alternative-interpretation", atom_keys=("b",)))))
    originals = {item["module_id"]: item for item in receipts(repo)}
    changed = deepcopy(originals["adaptive-selection"])
    for field in ("artifact_ids", "atom_ids", "artifact_bindings"):
        changed[field] = deepcopy(originals["alternative-interpretation"][field])
    changed["coverage_sha256"] = digest({key: value for key, value in changed.items() if key != "coverage_sha256"})
    with repo.workspace.transaction() as db:
        key = "extraction-coverage:" + task.task_id
        envelope = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0])
        envelope["modules"] = [changed if item["module_id"] == changed["module_id"] else item for item in envelope["modules"]]
        db.execute("UPDATE metadata SET value=? WHERE key=?", (json.dumps(envelope), key))
    with repo.workspace.connection() as db:
        with pytest.raises(FrameworkError, match="original committed coverage binding"):
            verify_extraction_module(repo, db, changed)


def test_scientific_object_key_cannot_shadow_the_typed_module_receipt_binding(tmp_path):
    repo, source, document = setup(tmp_path)
    task = authorize(repo, "extract")
    read_required(repo, task, document.spans[0].span_id)
    key = f"module:{source.source_id}:adaptive-selection"
    receipt, _, _ = submit(repo, task, ScienceDraft(kind="extract", text="Both receipt items keep their actual meanings.",
        atoms=(atom(document, key),), extraction_coverage=(module(source, document, atom_keys=(key,)),)))
    assert len([item for item in receipt.items if item.key == key]) == 2
    record = receipts(repo)[0]
    with repo.workspace.connection() as db:
        assert verify_extraction_module(repo, db, record) == record


def test_legacy_extraction_and_initial_gap_keep_their_original_contract(tmp_path):
    repo, _, document = setup(tmp_path, enabled=False)
    task = authorize(repo, "extract")
    package = repo.package(task)
    assert "scientific_coverage_contract" not in package.model_dump(mode="json")
    with repo.workspace.connection() as db:
        assert repo._gaps(db, "method")[0].needed_fact == json.loads(repo._question(db, "method")["data"])["question"]
    read_required(repo, task, document.spans[0].span_id)
    draft = ScienceDraft(kind="extract", text="Legacy source extraction remains valid.", atoms=(atom(document),))
    assert "extraction_coverage" not in draft.model_dump(mode="json")
    receipt, _, _ = submit(repo, task, draft)
    assert receipt.status == "recorded" and not receipts(repo)
