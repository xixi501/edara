"""Read-only compatibility proofs for the existing scientific run transaction.

The planner never imports facts, invokes a provider, consumes a response, or
decides a scientific verdict. The caller verifies the frozen source manifest
and supplies one consistent SQLite transaction.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.coverage import SourceScreening
from ..domain.live import LiveRunConfig
from ..domain.proposal import ArtifactRead, HypothesisCandidate, ProposalDraft, ProposalTaskPackage
from ..domain.science import (AtomDraft, DocumentRevision, EvidenceGap, EvidenceRelation,
    ParsedDocument, ParserIdentity, ReadRecord, ReviewRecord, ScienceDraft, Source,
    SourceCandidate, StatementDraft, TaskPackage)
from ..domain.workspace import Receipt, ScopedBlob
from ..profiles.live import _outline, validate_public_case
from .science_sources import digest


VERSION = "edara.scientific-continuation-plan/v1"
STAGES = ("parsed", "screening", "atom", "statement", "relation", "anchor", "gap_resolution", "source_review", "candidate")
ARTIFACT_STAGES = {"source_screening": "screening", **{kind: kind for kind in
    ("atom", "statement", "relation", "anchor", "gap_resolution")}}
ROW_KEYS = {
    "runs": ("run_id",), "questions": ("run_id", "target_id"), "proposal_goals": ("run_id", "target_id"),
    "proposal_artifacts": ("run_id", "artifact_id"), "proposal_heads": ("run_id", "family_id"),
    "proposal_invalidations": ("run_id", "artifact_id", "cause_id"), "live_configs": ("run_id",),
    "sources": ("run_id", "source_id"), "source_revisions": ("run_id", "source_id", "revision"),
    "source_aliases": ("run_id", "alias"), "source_targets": ("run_id", "source_id", "target_id"),
    "documents": ("run_id", "document_id"), "document_heads": ("run_id", "source_id"),
    "document_receipts": ("run_id", "operation_id", "parser_key"),
    "extraction_documents": ("run_id", "document_id", "target_id"),
    "user_material_imports": ("run_id", "import_id"), "user_material_batches": ("run_id",),
    "imported_fulltext_facts": ("run_id", "import_id"), "science_artifacts": ("run_id", "artifact_id"),
    "artifact_targets": ("run_id", "artifact_id", "target_id"), "artifact_tasks": ("run_id", "artifact_id", "task_id"),
    "science_reviews": ("run_id", "review_id"), "science_gaps": ("run_id", "gap_id"),
    "tasks": ("run_id", "task_id"), "packages": ("run_id", "package_id"),
    "science_reads": ("run_id", "task_id", "span_id"), "commits": ("run_id", "commit_id"),
    "science_commits": ("run_id", "task_id"), "failures": ("run_id", "task_id"),
    "proposal_commits": ("run_id", "task_id"), "proposal_reads": ("run_id", "task_id", "artifact_id"),
    "proposal_dependencies": ("run_id", "artifact_id", "dependency_id", "kind"),
    "consumption": ("operation_id",), "operations": ("operation_id",),
    "operation_scopes": ("operation_id", "scope_id"), "tools": ("run_id", "operation_id"),
    "operation_raw_responses": ("operation_id",), "operation_metering": ("operation_id",),
    "attempts": ("operation_id", "number"), "format_repairs": ("run_id", "task_id"),
    "scopes": ("scope_id",),
    "metadata": ("key",),
}
AUDITED_PROVENANCE_CONSUMERS = {
    "edara/framework/context/builder.py", "edara/framework/storage/material_coverage.py",
    "edara/framework/storage/science_submission.py", "edara/framework/storage/science_sources.py",
    # X41 adds opt-in declarations and independent coverage/contribution duties.
    # Existing immutable drafts still undergo the native schema, response and
    # exact dependency checks below. A changed interpretation must instead name
    # the affected stage in the operator's complete per-file declaration.
    "edara/framework/domain/science.py", "edara/framework/domain/science_output.py",
    "edara/framework/domain/coverage.py", "edara/framework/storage/proposal_context.py",
    "edara/framework/domain/proposal.py", "edara/framework/domain/proposal_output.py",
    "edara/framework/design/rules.py", "edara/framework/storage/proposal_submission.py",
    "edara/framework/storage/contribution_review.py", "edara/framework/storage/review_pairs.py",
    "edara/framework/storage/review_workflow.py", "edara/framework/evaluation/proposal.py",
    # Actual delivery and explicit activation affect present eligibility. A
    # declaration must still bind the exact reviewed diff; this never exempts
    # changed source/schema/parser semantics from their affected stages.
    "edara/framework/storage/review_diagnostics.py", "edara/framework/storage/worker_delivery.py",
    "edara/framework/storage/scientific_validation.py",
}
SCIENCE_VALIDATORS = {
    "domain/science.py", "domain/science_output.py", "domain/coverage.py", "domain/contracts.py",
    "storage/science_sources.py", "storage/science_submission.py", "storage/review_diagnostics.py",
    "storage/material_coverage.py", "storage/proposal_context.py", "context/builder.py",
    "domain/proposal.py", "domain/proposal_output.py", "design/rules.py", "storage/proposal_submission.py",
    "storage/contribution_review.py", "storage/review_pairs.py", "storage/review_workflow.py",
    "storage/proposal_facts.py", "evaluation/proposal.py",
    "storage/worker_delivery.py", "storage/scientific_validation.py",
    "literature/parser.py", "literature/docling_child.py",
}


def current_source_manifest():
    """The same package files covered by framework source_version(), by hash."""
    from .. import version
    root = Path(version.__file__).resolve().parent
    paths = [*root.rglob("*.py"), *(root.parent / name for name in ("artifacts.py", "path_utils.py", "errors.py"))]
    return {path.relative_to(root.parent.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths)}


def current_runtime_identity():
    from ..version import _runtime_dependencies
    return {"python": list(sys.version_info[:3]), "dependencies": _runtime_dependencies()}


def _fail(message, code="corrupt_continuation_state"):
    raise FrameworkError(code, message)


def _runtime_files(runtime):
    if not isinstance(runtime, dict) or set(runtime) != {"python", "dependencies"} or not isinstance(runtime["dependencies"], dict):
        _fail("A complete Python and dependency identity is required", "invalid_continuation_changes")
    return {"@runtime/python": digest(runtime["python"]),
        **{"@runtime/dependencies/" + name: digest(value) for name, value in runtime["dependencies"].items()}}


def _changes(identity, changes):
    required = {"predecessor_source_version", "old_files", "new_files", "old_runtime", "new_runtime"}
    if not isinstance(identity, dict) or set(identity) != required or not isinstance(changes, (list, tuple)):
        _fail("Compatibility must bind both complete source/runtime manifests", "invalid_continuation_changes")
    for key in ("old_files", "new_files"):
        files = identity[key]
        if not isinstance(files, dict) or not files or any(not isinstance(p, str) or p.startswith("@")
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha) for p, sha in files.items()):
            _fail("Source manifests require canonical paths and SHA-256 values", "invalid_continuation_changes")
    before = {**identity["old_files"], **_runtime_files(identity["old_runtime"])}
    after = {**identity["new_files"], **_runtime_files(identity["new_runtime"])}
    expected = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    declared, affected = set(), {stage: [] for stage in STAGES}
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"path", "before_sha256", "after_sha256", "affects", "reason"}:
            _fail("Every source/runtime change needs its exact hashes, impacts and reason", "invalid_continuation_changes")
        path, impacts = change["path"], change["affects"]
        if (not isinstance(path, str) or path not in expected or path in declared
                or change["before_sha256"] != before.get(path) or change["after_sha256"] != after.get(path)
                or not isinstance(impacts, list) or any(not isinstance(stage, str) for stage in impacts)
                or len(impacts) != len(set(impacts)) or not set(impacts) <= {*STAGES, "eligibility"}
                or not isinstance(change["reason"], str) or not change["reason"].strip()):
            _fail("The impact declaration differs from the complete manifest diff", "invalid_continuation_changes")
        scientific = any(path.endswith("/" + name) for name in SCIENCE_VALIDATORS)
        provenance_only = path in AUDITED_PROVENANCE_CONSUMERS and impacts == ["eligibility"]
        if (scientific or path.startswith("@runtime/")) and not provenance_only and not set(impacts).intersection(STAGES):
            _fail("A changed scientific validator/runtime cannot be declared scientifically irrelevant: " + path,
                "invalid_continuation_changes")
        declared.add(path)
        for stage in set(impacts).intersection(STAGES):
            affected[stage].append({"code": "declared_change", "detail": path + ": " + change["reason"]})
    if declared != expected:
        _fail("Undeclared source/runtime changes remain", "invalid_continuation_changes")
    return affected


def _target_sources(rows):
    result = []
    for row in rows:
        if not isinstance(row, dict):
            _fail("Target sources require verified PDF bindings", "invalid_continuation_sources")
        raw = row.get("raw_sha256", row.get("content_sha256"))
        size = row.get("raw_size_bytes", row.get("size_bytes"))
        candidate = SourceCandidate.model_validate(row["candidate"]).model_dump(mode="json")
        if (not isinstance(row.get("reference_id"), str) or not row["reference_id"]
                or not isinstance(raw, str) or not re.fullmatch(r"[0-9a-f]{64}", raw)
                or type(size) is not int or size < 0):
            _fail("Target PDF identity is incomplete", "invalid_continuation_sources")
        result.append({"reference_id": row["reference_id"], "raw_sha256": raw, "raw_size_bytes": size,
            "candidate": candidate})
    if len({row["reference_id"] for row in result}) != len(result):
        _fail("Duplicate target source references", "invalid_continuation_sources")
    return sorted(result, key=lambda row: row["reference_id"])


def plan_continuation(repo, db, *, target_config, target_parser, target_sources, source_identity, changes):
    """Return a deterministic plan containing original IDs and exact provenance.

Source-manifest authenticity is verified by the frozen interpreter at the
operator boundary. This function binds that identity to the predecessor and
checks the native saved scientific facts, without reopening or mutating it.
"""
    if not db.in_transaction:
        _fail("Planning requires a consistent caller-owned SQLite transaction", "continuation_snapshot_required")
    try:
        return _plan(repo, db, target_config=target_config, target_parser=target_parser,
            target_sources=target_sources, source_identity=source_identity, changes=changes)
    except ValidationError as error:
        _fail("Saved continuation evidence fails its native schema: " +
            json.dumps(error.errors(include_input=False, include_context=False, include_url=False)))
    except (KeyError, TypeError, ValueError, OSError) as error:
        _fail("Saved continuation evidence cannot be verified: " + str(error))


def _plan(repo, db, *, target_config, target_parser, target_sources, source_identity, changes):
    config = LiveRunConfig.model_validate(target_config)
    parser = ParserIdentity.model_validate(target_parser)
    targets = _target_sources(target_sources)
    impacts = _changes(source_identity, changes)
    if (source_identity["new_files"] != current_source_manifest()
            or source_identity["new_runtime"] != current_runtime_identity()):
        _fail("The compatibility plan does not describe the current package/runtime", "continuation_source_mismatch")
    run_id, target = repo.run_id, "method"
    from .scientific_validation import activation_mode
    mode = activation_mode(repo, db, config)
    materials_only = mode == "materials_only_validation"
    activation = ({**config.scientific_validation.model_dump(mode="json"), "mode": mode}
                  if config.scientific_validation is not None else None)
    proof, blobs, owners = {}, {}, {run_id: repo}

    def rows(table, keys, where="", args=(), *, owner=None):
        if ROW_KEYS.get(table) != keys:
            _fail("Unknown continuation evidence table/key")
        owner = run_id if owner is None else owner
        if owner not in owners:
            _fail("Scientific provenance escaped its verified continuation chain")
        values = [dict(row) for row in db.execute("SELECT * FROM " + table + " WHERE run_id=?" + where + " ORDER BY rowid", (owner, *args))]
        for row in values:
            key = {name: row[name] for name in keys}
            reference = {"table": table, "key": key, "row_sha256": digest(row)}
            proof[(table, digest(key))] = reference
        return values

    def optional_rows(table, keys):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return rows(table, keys)
        return []

    def ref(table, key):
        return proof[(table, digest(key))]

    def blob(value, binary=False):
        from ..domain.science import BinaryBlob
        value = (BinaryBlob if binary else ScopedBlob).model_validate(value)
        if value.run_id not in owners:
            _fail("A saved blob escaped its verified original run")
        owner = owners[value.run_id]
        content = (owner.binary if binary else owner.blobs).get(value)
        record = {"kind": "binary" if binary else "json", **value.model_dump(mode="json")}
        blobs[(record["run_id"], record["kind"], record["sha256"])] = record
        return content

    def operation_evidence(operation):
        blob(json.loads(operation["request_ref"]))
        if operation["response_ref"]:
            blob(json.loads(operation["response_ref"]))
        # These operation-keyed tables intentionally have no run_id column.
        # Ownership was checked by the operations query before this lookup.
        for table in ("operation_raw_responses", "operation_metering", "attempts", "operation_scopes"):
            for evidence in db.execute("SELECT * FROM " + table + " WHERE operation_id=?", (operation["operation_id"],)):
                evidence = dict(evidence)
                key = {name: evidence[name] for name in ROW_KEYS[table]}
                proof[(table, digest(key))] = {"table": table, "key": key, "row_sha256": digest(evidence)}
                if table == "operation_raw_responses":
                    blob(json.loads(evidence["reference"]))

    info = rows("runs", ("run_id",))[0]
    if source_identity["predecessor_source_version"] != info["source_version"]:
        _fail("The frozen source manifest belongs to another predecessor", "continuation_source_mismatch")
    if not info["paused"] and not info["stopped"]:
        _fail("A running predecessor cannot supply a stable continuation", "continuation_source_active")
    from .scientific_continuation import _manifest, _row
    continuation = _manifest(repo, db)
    if continuation is not None:
        link = dict(db.execute("SELECT * FROM metadata WHERE key=?", ("scientific-continuation:" + run_id,)).fetchone())
        key = {"key": link["key"]}
        proof[("metadata", digest(key))] = {"table": "metadata", "key": key, "row_sha256": digest(link)}
        blob(json.loads(link["value"])["manifest"])
        for projected in continuation["projected_rows"]:
            if projected["table"] in {"science_artifacts", "science_reviews", "documents", "source_revisions", "proposal_artifacts", "proposal_dependencies"}:
                _row(db, projected)
    questions = rows("questions", ("run_id", "target_id"))
    if len(questions) != 1 or questions[0]["target_id"] != target:
        _fail("Only the method source-evidence stage is supported", "unsupported_continuation_stage")
    question = questions[0]
    goals = rows("proposal_goals", ("run_id", "target_id"))
    problem, _ = _outline(validate_public_case(config.public_case))
    if len(goals) != 1 or json.loads(goals[0]["data"])["problem"] != problem:
        _fail("The target configuration changes the original research problem", "continuation_problem_mismatch")
    if json.loads(question["data"])["question"] != problem["question"]:
        _fail("The original source question requires an explicit compatible target configuration", "continuation_problem_mismatch")
    proposals = rows("proposal_artifacts", ("run_id", "artifact_id"))
    if any(row["kind"] not in {"problem_anchor", "candidate"} for row in proposals):
        _fail("This continuation adapter supports proposal anchors and candidates, not later proposal judgments", "unsupported_continuation_stage")
    for row in proposals:
        value = json.loads(row["data"])
        if blob(value["content"]) != value["data"]:
            _fail("Original proposal content binding changed")
        if value["content_hash"] != row["content_hash"] or value["content_hash"] != digest(value["data"]):
            _fail("Original proposal content hash changed")
    proposal_edges = rows("proposal_dependencies", ROW_KEYS["proposal_dependencies"])
    for table, keys in (("proposal_heads", ("run_id", "family_id")),
            ("proposal_invalidations", ("run_id", "artifact_id", "cause_id")),
            ("science_gaps", ("run_id", "gap_id")), ("failures", ("run_id", "task_id"))):
        rows(table, keys)
    optional_rows("live_configs", ("run_id",))
    sources = {row["source_id"]: Source.model_validate_json(row["data"]) for row in rows("sources", ("run_id", "source_id"))}
    for table, keys in (("source_revisions", ("run_id", "source_id", "revision")),
            ("source_aliases", ("run_id", "alias")), ("source_targets", ("run_id", "source_id", "target_id")),
            ("document_receipts", ("run_id", "operation_id", "parser_key")),
            ("extraction_documents", ("run_id", "document_id", "target_id"))):
        rows(table, keys)
    imports = {row["document_id"]: row for row in optional_rows("user_material_imports", ("run_id", "import_id"))}
    optional_rows("user_material_batches", ("run_id",))
    optional_rows("imported_fulltext_facts", ("run_id", "import_id"))
    target_by_ref = {row["reference_id"]: row for row in targets}
    required = set(config.material_protocol.required_reference_ids)
    if config.material_protocol.initial_materials == "user_provided" and not required <= target_by_ref.keys():
        _fail("A required provided PDF is absent from the target binding", "invalid_continuation_sources")
    heads = {row["source_id"]: row["document_id"] for row in rows("document_heads", ("run_id", "source_id"))}
    documents, spans, by_document, native_documents = [], {}, {}, {}
    for row in sorted(rows("documents", ("run_id", "document_id")), key=lambda value: value["document_id"]):
        doc = DocumentRevision.model_validate_json(row["data"])
        native_documents[doc.document_id] = doc
        source = sources.get(doc.source_id)
        if doc.run_id != run_id or row["document_id"] != doc.document_id or row["source_id"] != doc.source_id or source is None or source.run_id != run_id:
            _fail("A source/document identity differs from its native row")
        raw, text, structure = blob(doc.raw, True), blob(doc.text), blob(doc.structure)
        native = ParsedDocument(parser=doc.parser, text=text, structure=structure,
            spans=tuple(span.model_dump(exclude={"run_id", "document_id", "span_id", "text_sha256"}) for span in doc.spans))
        if doc.cache_key != digest([doc.raw.sha256, doc.parser.model_dump(mode="json")]):
            _fail("Document cache identity differs from raw bytes and parser")
        for span in doc.spans:
            if (span.run_id != run_id or span.document_id != doc.document_id or span.span_id != doc.document_id + ":" + span.key
                    or span.text_sha256 != hashlib.sha256(native.text[span.start:span.end].encode()).hexdigest()):
                _fail("Original source span binding changed")
            spans[span.span_id] = span
        reasons = list(impacts["parsed"])
        if heads.get(doc.source_id) != doc.document_id:
            reasons.append({"code": "superseded_document", "detail": "The original source head selects another document"})
        if doc.parser != parser:
            reasons.append({"code": "parser_changed", "detail": "Parser/config/resources identity differs"})
        imported = imports.get(doc.document_id)
        if imported:
            offered = target_by_ref.get(imported["reference_id"])
            if (offered is None or offered["raw_sha256"] != doc.raw.sha256 or offered["raw_size_bytes"] != len(raw)
                    or SourceCandidate.model_validate(offered["candidate"]) not in source.candidates):
                reasons.append({"code": "provided_source_changed", "detail": imported["reference_id"]})
        else:
            try:
                for candidate in source.candidates:
                    repo._check_candidate_authorized(config, candidate)
            except FrameworkError:
                reasons.append({"code": "source_not_authorized", "detail": doc.source_id})
            if not config.material_protocol.supplemental_search:
                seed_titles = {row["title"] for row in config.seed_sources}
                if not any(candidate.title in seed_titles for candidate in source.candidates):
                    reasons.append({"code": "supplemental_source_not_authorized", "detail": doc.source_id})
        item = {"original_id": doc.document_id, "stage": "parsed", "status": "invalidated" if reasons else "retained",
            "reasons": reasons, "dependencies": [], "proof_refs": [ref("documents", {"run_id": run_id, "document_id": doc.document_id})]}
        documents.append(item); by_document[doc.document_id] = item

    task_cache, verified_manifests = {}, set()
    def actor(task_id, owner=None):
        owner = repo if owner is None else owner
        actor_key = owner.run_id, task_id
        if actor_key in task_cache:
            return task_cache[actor_key]
        task_rows = rows("tasks", ("run_id", "task_id"), " AND task_id=?", (task_id,), owner=owner.run_id)
        if len(task_rows) != 1:
            _fail("Scientific provenance lost its original actor")
        from .scientific_continuation import original_actor, _manifest, _row
        inherited = original_actor(owner, db, task_id)
        if inherited is not None:
            original, original_id = inherited
            owners[original.run_id] = original
            if owner.run_id not in verified_manifests:
                manifest = _manifest(owner, db)
                link = db.execute("SELECT * FROM metadata WHERE key=?", ("scientific-continuation:" + owner.run_id,)).fetchone()
                key = {"key": link["key"]}
                proof[("metadata", digest(key))] = {"table": "metadata", "key": key, "row_sha256": digest(dict(link))}
                blob(json.loads(link["value"])["manifest"])
                for projected in manifest["projected_rows"]:
                    if projected["table"] in {"science_artifacts", "science_reviews", "documents", "source_revisions", "proposal_artifacts", "proposal_dependencies"}:
                        _row(db, projected)
                verified_manifests.add(owner.run_id)
            for table in ("packages", "commits", "science_commits", "proposal_commits"):
                rows(table, ROW_KEYS[table], " AND task_id=?", (task_id,), owner=owner.run_id)
            task_cache[actor_key] = actor(original_id, original)
            return task_cache[actor_key]
        task = owner._task(db, task_id)
        if task.run_id != owner.run_id or task.target_id != target:
            _fail("Original task identity or target changed")
        package_rows = rows("packages", ("run_id", "package_id"), " AND task_id=?", (task_id,), owner=owner.run_id)
        if len(package_rows) != 1:
            _fail("Scientific provenance lost its frozen package")
        package_type = ProposalTaskPackage if task.work_kind in {"candidate", "revise_candidate"} else TaskPackage
        package = package_type.model_validate_json(package_rows[0]["data"])
        if package.run_id != owner.run_id or package.task_id != task_id or package.package_id != task.package_id:
            _fail("Original package identity changed")
        read_rows = rows("science_reads", ("run_id", "task_id", "span_id"), " AND task_id=?", (task_id,), owner=owner.run_id)
        reads = tuple(sorted((ReadRecord.model_validate_json(row["data"]) for row in read_rows), key=lambda read: read.span_id))
        for read in reads:
            span = spans.get(read.span_id)
            if read.run_id != owner.run_id or read.task_id != task_id or span is None or read.document_id != span.document_id or read.text_sha256 != span.text_sha256:
                _fail("An original actual-read record differs from its source bytes")
        if owner.run_id != run_id:
            for document_id in sorted({read.document_id for read in reads}):
                original_rows = rows("documents", ROW_KEYS["documents"], " AND document_id=?", (document_id,), owner=owner.run_id)
                if len(original_rows) != 1:
                    _fail("Original inherited readings lost their document")
                original = DocumentRevision.model_validate_json(original_rows[0]["data"])
                projected = native_documents[document_id]
                def binding(document):
                    return {"source_id": document.source_id, "raw": document.raw.sha256, "text": document.text.sha256,
                        "structure": document.structure.sha256, "parser": document.parser.model_dump(mode="json"),
                        "spans": [span.model_dump(mode="json", exclude={"run_id"}) for span in document.spans]}
                if binding(original) != binding(projected):
                    _fail("Projected scientific input differs from the original actor's document")
                blob(original.raw, True); blob(original.text); blob(original.structure)
        commits = rows("commits", ("run_id", "commit_id"), " AND task_id=?", (task_id,), owner=owner.run_id)
        science_commits = rows("science_commits", ("run_id", "task_id"), " AND task_id=?", (task_id,), owner=owner.run_id)
        proposal_commits = rows("proposal_commits", ROW_KEYS["proposal_commits"], " AND task_id=?", (task_id,), owner=owner.run_id)
        repairs = rows("format_repairs", ROW_KEYS["format_repairs"], " AND task_id=?", (task_id,), owner=owner.run_id)
        receipt = draft = response = None
        is_proposal = isinstance(package, ProposalTaskPackage)
        scientific_commits = proposal_commits if is_proposal else science_commits
        if (bool(commits) != bool(scientific_commits) or len(commits) > 1
                or (science_commits if is_proposal else proposal_commits)):
            _fail("Scientific commit and receipt disagree")
        if commits:
            receipt = Receipt.model_validate_json(commits[0]["data"])
            if (receipt.run_id != owner.run_id or receipt.task_id != task_id or receipt.commit_id != commits[0]["commit_id"]
                    or commits[0]["fingerprint"] != scientific_commits[0]["fingerprint"]):
                _fail("Original scientific receipt identity changed")
            draft = (ProposalDraft if is_proposal else ScienceDraft).model_validate(blob(receipt.content))
            if draft.kind != task.work_kind or (draft.kind == "review") != (task.role == "reviewer"):
                _fail("Original actor role and scientific output disagree")
            if is_proposal:
                artifact_read_rows = rows("proposal_reads", ROW_KEYS["proposal_reads"], " AND task_id=?", (task_id,), owner=owner.run_id)
                for reading_row in artifact_read_rows:
                    reading = ArtifactRead.model_validate_json(reading_row["data"])
                    if reading.artifact_id != reading_row["artifact_id"] or reading.artifact_id not in package.artifact_ids:
                        _fail("Original proposal actual-read binding changed")
                    original = owner._any_artifact(db, reading.artifact_id)
                    if reading.content_hash != original["content_hash"] or reading.kind != original["kind"]:
                        _fail("Original proposal read differs from its immutable source object")
                if not set(task.input_artifact_ids) <= {row["artifact_id"] for row in artifact_read_rows}:
                    _fail("Original proposal omitted a mandatory actual artifact read")
            consumed = rows("consumption", ("operation_id",), " AND owner_id=?", (receipt.commit_id,), owner=owner.run_id)
            call_ids = []
            for consumed_row in consumed:
                operation_rows = rows("operations", ("operation_id",), " AND operation_id=?", (consumed_row["operation_id"],), owner=owner.run_id)
                if len(operation_rows) != 1:
                    _fail("A consumed scientific response is absent")
                operation = operation_rows[0]
                if operation["task_id"] != task_id or operation["phase"] not in {"received", "received_unsettled"} or not operation["response_ref"]:
                    _fail("The scientific receipt does not own a captured original response")
                operation_evidence(operation)
                call_ids.append(operation["operation_id"])
            response = owner._bind_response(db, task_id, call_ids, draft)
            if is_proposal and owner.workspace.identity["mode"] == "live" and not materials_only:
                # Recheck the saved delivered package, exact artifact payloads
                # and source text without invoking the context builder or
                # recording any fresh reads in the real source workspace.
                owner._prepared_artifact_coverage(db, task, call_ids,
                    tuple(ArtifactRead.model_validate_json(row["data"]) for row in artifact_read_rows))
            if not is_proposal and activation is not None and not materials_only:
                from .scientific_validation import configuration
                source_validation = configuration(owner, db, target)
                if source_validation and source_validation["validation_scope"] == activation["validation_scope"]:
                    # New results of this validation must satisfy the current
                    # actual-worker delivery contract before another engineering
                    # branch activates them. Earlier, non-activated scientific
                    # history is only audited, never retrospectively rejudged.
                    from .worker_delivery import collect_worker_delivery, require_package, require_sources
                    delivered = collect_worker_delivery(owner, db, task, call_ids)
                    require_package(delivered, task, package)
                    require_sources(delivered, reads)
            from .format_repair import original_request, repair_row_for_operation, scientific_object, semantic_form
            from langchain_core.messages import messages_from_dict
            for repair in repairs:
                record = json.loads(repair["data"])
                attempts = record.get("attempts", ())
                original_id = repair["original_operation_id"]
                attempt_ids = [item.get("operation_id") for item in attempts]
                if (record.get("original_operation_id") != original_id or record.get("operation_id") != repair["operation_id"]
                        or repair["operation_id"] != original_id + "/format-repair" or original_id not in call_ids
                        or len(attempt_ids) != len(set(attempt_ids))):
                    _fail("Original format-repair lineage identity changed")
                for number, item in enumerate(attempts, 1):
                    expected_id = original_id + ("/format-repair" if number == 1 else "/format-repair-" + str(number))
                    if item.get("attempt") != number or item.get("operation_id") != expected_id or expected_id not in call_ids:
                        _fail("Original format-repair attempt differs from its exact consumed operation")
                accepted = [item for item in attempts if item.get("code") == "accepted"]
                if accepted:
                    if len(accepted) != 1 or attempts[-1] != accepted[0]:
                        _fail("Original format-repair accepted position changed")
                    selected = owner._bind_response(db, task_id, (accepted[0]["operation_id"],), draft)
                    original = owner._operation(db, original_id, task_id)
                    original_response = messages_from_dict([blob(json.loads(original["response_ref"]))])[0]
                    corrected_response = messages_from_dict([blob(json.loads(selected["response_ref"]))])[0]
                    original_form = semantic_form(scientific_object(original_response))
                    if record.get("content_fingerprint") != digest(original_form):
                        _fail("Original format-repair content fingerprint changed")
                    if original_form != semantic_form(scientific_object(corrected_response)):
                        _fail("The retained format correction changed scientific content")
                    response = selected
            current, seen = response["operation_id"], set()
            while current is not None:
                if current in seen:
                    _fail("Original correction binding contains a cycle")
                seen.add(current)
                found = repair_row_for_operation(db, owner.run_id, current)
                if found is not None:
                    if found[0]["task_id"] != task_id:
                        _fail("Original format correction changed its task")
                    if current == response["operation_id"]:
                        accepted = [attempt for attempt in found[1].get("attempts", ()) if attempt.get("code") == "accepted"]
                        if len(accepted) != 1 or accepted[0].get("operation_id") != current:
                            _fail("The submitted format response differs from its accepted attempt binding")
                    prior = found[0]["original_operation_id"]
                else:
                    key = "policy-correction-operation:" + current
                    binding = db.execute("SELECT * FROM metadata WHERE key=?", (key,)).fetchone()
                    prior = None
                    if binding is not None:
                        record = json.loads(binding["value"])
                        pair_key = "policy-selection-correction:" + owner.run_id + ":" + record["choice_fingerprint"]
                        pair = db.execute("SELECT * FROM metadata WHERE key=?", (pair_key,)).fetchone()
                        if pair is None or pair["value"] != binding["value"] or record["operation_id"] != current:
                            _fail("Policy correction binding lost its original feedback opportunity")
                        for evidence in (binding, pair):
                            proof[("metadata", digest({"key": evidence["key"]}))] = {"table": "metadata",
                                "key": {"key": evidence["key"]}, "row_sha256": digest(dict(evidence))}
                        prior = record["original_operation_id"]
                if prior is not None and prior not in call_ids:
                    _fail("A correction ancestor is absent from its original receipt consumption")
                current = prior
            original_request(owner, db, response["operation_id"],
                owner.blobs.get(ScopedBlob.model_validate_json(response["request_ref"])))
        task_cache[actor_key] = owner, task, package, reads, receipt, draft, response
        return task_cache[actor_key]

    artifact_rows = rows("science_artifacts", ("run_id", "artifact_id"))
    if any(row["kind"] not in ARTIFACT_STAGES for row in artifact_rows):
        _fail("An unsupported source-evidence artifact requires a compatible adapter", "unsupported_continuation_stage")
    rows("artifact_targets", ("run_id", "artifact_id", "target_id"))
    authors = rows("artifact_tasks", ("run_id", "artifact_id", "task_id"))
    for row in authors:
        actor(row["task_id"])
    for row in rows("extraction_documents", ROW_KEYS["extraction_documents"]):
        actor(row["task_id"])
    records = {row["artifact_id"]: json.loads(row["data"]) for row in artifact_rows}
    artifacts, by_artifact = [], {}
    order = {kind: index for index, kind in enumerate(("source_screening", "atom", "statement", "relation", "anchor", "gap_resolution"))}
    positions = {row["artifact_id"]: index for index, row in enumerate(artifact_rows)}
    for row in sorted(artifact_rows, key=lambda value: (min(order[value["kind"]], 4), positions[value["artifact_id"]])):
        identity, kind = row["artifact_id"], row["kind"]
        record = records[identity]
        if any(record.get(key) != row[key] for key in ("artifact_id", "task_id", "kind")):
            _fail("A scientific artifact differs from its indexed identity")
        origin, task, package, reads, receipt, draft, _ = actor(row["task_id"])
        data = record["data"]
        dependencies = tuple(ReadRecord.model_validate(value) for value in record.get("dependencies", ()))
        if not set(dependencies) <= set(reads):
            _fail("Artifact dependencies were not read by its original author")
        document_ids = sorted({read.document_id for read in dependencies})
        stage, reasons = ARTIFACT_STAGES[kind], list(impacts[ARTIFACT_STAGES[kind]])
        if kind == "atom":
            item = AtomDraft.model_validate(data); declared = draft.atoms if draft else ()
        elif kind == "statement":
            item = StatementDraft.model_validate(data); declared = draft.statements if draft else ()
        elif kind == "source_screening":
            item = SourceScreening.model_validate({key: value for key, value in data.items()
                if key not in {"document_id", "status", "scientific_approval"}})
            declared = draft.source_screenings if draft else ()
            if data.get("status") != "author_reading_choice" or data.get("scientific_approval") is not False:
                _fail("Author screening was promoted to scientific approval")
            screened = native_documents.get(data["document_id"])
            if (screened is None or screened.source_id != item.source_id
                    or any(read.document_id != screened.document_id for read in dependencies)):
                _fail("Author screening changed its original source/document binding")
            document_ids = sorted(set(document_ids) | {data["document_id"]})
        elif kind == "relation":
            relation = EvidenceRelation.model_validate({**data, "artifact_id": identity, "run_id": run_id, "task_id": task.task_id})
            from ..domain.science import RelationDraft
            item = RelationDraft.model_validate({key: data[key] for key in RelationDraft.model_fields})
            declared = draft.relations if draft else ()
            for endpoint, expected_kind, original_key in ((relation.atom_id, "atom", relation.atom_key),
                    (relation.statement_id, "statement", relation.statement_key)):
                if endpoint not in records or records[endpoint]["kind"] != expected_kind or records[endpoint]["data"]["key"] != original_key:
                    _fail("A relation no longer binds its original endpoints")
                if not any(author["artifact_id"] == endpoint and author["task_id"] == row["task_id"] for author in authors):
                    _fail("A relation endpoint was not submitted by its original author")
            if relation.target_id != target or relation.question_revision != package.question_revision:
                _fail("Relation question binding changed")
            document_ids = sorted(set(document_ids))
        else:
            if draft is None or draft.kind != {"anchor": "synthesize", "gap_resolution": "resolve_gap"}[kind]:
                _fail("The synthesis object has no committed original scientific response")
            expected = {"target_id": task.target_id, "question": package.question,
                "question_revision": package.question_revision, "evidence_revision": package.evidence_revision,
                "text": draft.text, "conclusion": draft.conclusion,
                "evidence_artifact_ids": list(draft.artifact_ids),
                "span_ids": sorted({span for key in draft.artifact_ids for span in repo._artifact_spans(db, key)}),
                "document_scope_ids": list(package.document_ids)}
            if kind == "gap_resolution":
                expected.update(gap_ids=[gap.gap_id for gap in package.gaps if gap.status == "open"], resolved=draft.gap_resolved)
            if data != expected or not set(draft.artifact_ids) <= by_artifact.keys():
                _fail("The synthesis object differs from its exact original evidence, scope or response")
            if not set(draft.artifact_ids) <= set(package.eligible_evidence_ids or package.artifact_ids):
                _fail("The synthesis adopted evidence outside its original authorized scope")
            item, declared = None, ()
            if any(by_artifact[key]["status"] != "retained" for key in draft.artifact_ids):
                reasons.append({"code": "invalidated_evidence", "detail": "An adopted synthesis dependency changed"})
        if (kind in {"relation", "anchor", "gap_resolution"} and dependencies != reads or kind not in {"relation", "anchor", "gap_resolution"}
                and {read.span_id for read in dependencies} != set(item.span_ids)):
            _fail("Scientific dependencies differ from the original adopted source set")
        if receipt is None:
            reasons.append({"code": "uncommitted_draft", "detail": "No formal scientific receipt"})
        elif kind not in {"anchor", "gap_resolution"} and item not in declared:
            _fail("Scientific artifact is absent from its committed original response")
        elif receipt.status not in {"recorded", "partial"}:
            reasons.append({"code": "unaccepted_submission", "detail": receipt.status})
        if not repo._artifact_current(db, repo._artifact(db, identity)):
            reasons.append({"code": "stale_artifact", "detail": "The original dependency or question is no longer current"})
        for document in document_ids:
            if document not in by_document:
                _fail("An artifact dependency document is missing")
            if by_document[document]["status"] != "retained":
                reasons.append({"code": "invalidated_document", "detail": document})
        deps = document_ids
        if kind == "relation":
            deps = [*deps, data["atom_id"], data["statement_id"]]
            for endpoint in (data["atom_id"], data["statement_id"]):
                if by_artifact[endpoint]["status"] != "retained":
                    reasons.append({"code": "invalidated_endpoint", "detail": endpoint})
        elif kind in {"anchor", "gap_resolution"}:
            deps = [*deps, *data["evidence_artifact_ids"]]
        planned = {"original_id": identity, "stage": stage, "status": "invalidated" if reasons else "retained",
            "reasons": reasons, "dependencies": deps,
            "proof_refs": [ref("science_artifacts", {"run_id": run_id, "artifact_id": identity})]}
        artifacts.append(planned); by_artifact[identity] = planned

    review_rows = rows("science_reviews", ("run_id", "review_id"))
    review_candidates = [(row, repo, ref("science_reviews", {"run_id": run_id, "review_id": row["review_id"]}), False)
        for row in review_rows]
    live_review_ids = {row["review_id"] for row in review_rows}
    for identity, inherited in (continuation or {}).get("original_reviews", {}).items():
        if identity in live_review_ids:
            continue
        original = _row(db, inherited["proof"])
        if inherited["status"] != "invalidated":
            _fail("A retained inherited review disappeared from the active projection")
        owner_id = original["run_id"]
        lineages = [db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=? AND target_id=?", (key, target)).fetchone()
            for key in (run_id, owner_id)]
        if not all(lineages) or lineages[0][0] != lineages[1][0]:
            _fail("A historical review escaped its research lineage")
        from .proposal_repository import ProposalRepository
        owner = owners.setdefault(owner_id, ProposalRepository(repo.workspace, owner_id, verify=False))
        proof[("science_reviews", digest(inherited["proof"]["key"]))] = inherited["proof"]
        review_candidates.append((original, owner, inherited["proof"], True))

    reviews = []
    for row, actor_owner, review_proof, inherited_invalid in sorted(review_candidates, key=lambda value: value[0]["review_id"]):
        review = ReviewRecord.model_validate_json(row["data"])
        origin, task, package, reads, receipt, draft, response = actor(row["task_id"], actor_owner)
        if (any(getattr(review, key) != row[key] for key in ("review_id", "artifact_id"))
                or review.run_id != origin.run_id or review.task_id != task.task_id):
            _fail("Original review row identity changed")
        if (task.role != "reviewer" or task.work_kind != "review" or review.artifact_id not in package.review_artifact_ids
                or tuple(review.read_set) != reads or receipt is None or receipt.status not in {"recorded", "partial"}
                or origin._task(db, task.task_id).role != "reviewer"
                or db.execute("SELECT 1 FROM artifact_tasks WHERE run_id=? AND artifact_id=? AND task_id=?",
                    (origin.run_id, review.artifact_id, task.task_id)).fetchone()):
            _fail("Original review lost its independent task, actual reads or formal receipt")
        from ..domain.science import ReviewItem
        judgment = ReviewItem.model_validate({key: getattr(review, key) for key in ReviewItem.model_fields})
        if judgment not in draft.reviews or review.artifact_id not in by_artifact:
            _fail("The committed review is absent from its original scientific response")
        from .review_diagnostics import diagnose, require_request_package, require_request_sources
        defects = diagnose(origin, db, task, package.model_copy(update={"review_artifact_ids": (review.artifact_id,)}),
            ScienceDraft(kind="review", text=draft.text, reviews=(judgment,)))
        if defects and not impacts["source_review"] and not inherited_invalid:
            _fail("Original committed review fails source coverage/quality checks: " + defects[0].code)
        if origin.workspace.identity["mode"] == "live" and not materials_only:
            require_request_package(origin, db, task, package, response)
            require_request_sources(origin, package, response)
        reasons = list(impacts["source_review"])
        if inherited_invalid:
            reasons.append({"code": "inherited_review_invalidation", "detail": "An earlier continuation withdrew current eligibility; the original judgment remains historical"})
        if defects:
            reasons.append({"code": "current_review_contract", "detail": defects[0].code})
        if review.rules_version != "source-faithfulness/v1":
            reasons.append({"code": "review_rules_changed", "detail": review.rules_version})
        if by_artifact[review.artifact_id]["status"] != "retained":
            reasons.append({"code": "invalidated_review_object", "detail": review.artifact_id})
        reviews.append({"original_id": review.review_id, "stage": "source_review",
            "status": "invalidated" if reasons else "retained", "reasons": reasons,
            "dependencies": [review.artifact_id], "verdict": review.verdict, "eligible": not reasons,
            "proof_refs": [review_proof]})

    proposal_items = []
    proposal_records = {row["artifact_id"]: json.loads(row["data"]) for row in proposals}
    for row in proposals:
        record = proposal_records[row["artifact_id"]]
        identity, kind = row["artifact_id"], row["kind"]
        if any(record.get(key) != row[key] for key in ("artifact_id", "family_id", "version", "task_id", "subject_id", "kind")):
            _fail("A proposal version differs from its indexed original identity")
        if record["target_id"] != target or record["rules_version"] != "proposal-rules/v1":
            _fail("The original proposal target/rules binding changed")
        reasons = list(impacts["candidate"]) if kind == "candidate" else []
        dependencies = []
        for edge in (edge for edge in proposal_edges if edge["artifact_id"] == identity):
            if edge["kind"] == "artifact":
                key = edge["dependency_id"]
                if key not in by_artifact and key not in proposal_records:
                    _fail("A proposal dependency lost its original object")
                source_record = records.get(key, proposal_records.get(key))
                if digest(source_record["data"]) != edge["fingerprint"]:
                    _fail("A proposal dependency fingerprint changed")
                dependencies.append(key)
                if key in by_artifact and by_artifact[key]["status"] != "retained":
                    reasons.append({"code": "invalidated_candidate_dependency", "detail": key})
            elif edge["kind"] == "problem":
                if edge["dependency_id"] != target or edge["fingerprint"] != digest(problem):
                    _fail("A proposal problem dependency changed")
            elif edge["kind"] == "evidence_projection":
                if edge["fingerprint"] != repo._evidence_view(db, target, record.get("projection_atoms", ())).fingerprint:
                    reasons.append({"code": "stale_evidence_projection", "detail": identity})
            else:
                _fail("An unsupported proposal dependency requires an explicit compatibility adapter")
        if not repo._proposal_current(db, record):
            reasons.append({"code": "stale_proposal", "detail": "The original exact version is no longer current"})
        if kind == "problem_anchor":
            creators = rows("tasks", ROW_KEYS["tasks"], " AND task_id=?", (row["task_id"],))
            if len(creators) != 1:
                _fail("The original problem anchor lost its preparation actor")
            task = repo._task(db, row["task_id"])
            if task.role != "policy" or task.target_id not in {None, "root", target}:
                _fail("The original problem anchor changed its preparation authority")
            from .scientific_continuation import original_actor
            inherited = original_actor(repo, db, task.task_id)
            if inherited is not None:
                owner, original_id = inherited
                owners[owner.run_id] = owner
                rows("tasks", ROW_KEYS["tasks"], " AND task_id=?", (original_id,), owner=owner.run_id)
                if owner._task(db, original_id).role != "policy":
                    _fail("The inherited problem preparation actor is not the original Policy")
        if kind == "candidate":
            origin, task, package, reads, receipt, draft, _ = actor(row["task_id"])
            value = HypothesisCandidate.model_validate(record["data"])
            if receipt is None or receipt.status != "recorded" or draft.candidate != value:
                _fail("A candidate has no exact formally committed original author response")
            if (record["source_reads"] != [read.model_dump(mode="json") for read in reads]
                    or record["subject_id"] != task.subject_id or package.subject_id != task.subject_id):
                _fail("A candidate lost its original source reads or subject authorization")
            material_ids = {key for use in value.material_uses for key in (use.atom_id, *use.evidence_ids)}
            if material_ids != set(dependencies):
                _fail("A candidate's exact declared material dependency set changed")
            if record["subject_id"] not in {subject["subject_id"] for subject in json.loads(goals[0]["data"])["subjects"]}:
                _fail("A candidate escaped its original research subject")
            from ..design.rules import bind_materials
            bound = bind_materials(value, [repo._any_artifact(db, key) for key in material_ids])
            if record["bound_materials"] != [item.model_dump(mode="json") for item in bound]:
                _fail("The candidate's original conditions and limitations binding changed")
            if any(not repo._artifact_usable(db, repo._artifact(db, key)) for key in material_ids):
                reasons.append({"code": "unqualified_candidate_material", "detail": identity})
        proposal_items.append({"original_id": identity, "stage": kind,
            "status": "invalidated" if reasons else "retained", "reasons": reasons,
            "dependencies": sorted(set(dependencies)),
            "proof_refs": [ref("proposal_artifacts", {"run_id": run_id, "artifact_id": identity})]})

    gaps = []
    for row in rows("science_gaps", ("run_id", "gap_id")):
        gap = EvidenceGap.model_validate_json(row["data"])
        if gap.target_id != target or gap.gap_id != row["gap_id"]:
            _fail("Original gap identity changed")
        reasons = []
        if gap.status == "resolved":
            resolution = records.get(gap.resolution_id)
            if (resolution is None or resolution["kind"] != "gap_resolution"
                    or gap.gap_id not in resolution["data"]["gap_ids"] or not resolution["data"]["resolved"]):
                _fail("The resolved gap lost its exact formally reviewed resolution")
            if not repo._artifact_usable(db, repo._artifact(db, gap.resolution_id)):
                _fail("The resolved gap has no original independent accepted source review")
            if (by_artifact[gap.resolution_id]["status"] != "retained"
                    or not any(item["eligible"] and item["verdict"] == "accepted"
                        and gap.resolution_id in item["dependencies"] for item in reviews)):
                reasons.append({"code": "invalidated_gap_resolution", "detail": gap.resolution_id})
        if not set(gap.affected_ids) <= by_artifact.keys() or not set(gap.original_review_ids) <= {row["original_id"] for row in reviews}:
            _fail("An unresolved gap lost its exact affected object or original judgment")
        gaps.append({"original_id": gap.gap_id, "stage": "obligation", "status": "invalidated" if reasons else "retained", "reasons": reasons,
            "dependencies": [*gap.affected_ids, *gap.original_review_ids, *([gap.resolution_id] if gap.resolution_id else [])],
            "proof_refs": [ref("science_gaps", {"run_id": run_id, "gap_id": gap.gap_id})]})
    unsubmitted = []
    pending_rows = [(dict(row), repo) for row in db.execute("SELECT t.task_id,f.code FROM tasks t LEFT JOIN commits c USING(run_id,task_id) "
            "LEFT JOIN failures f USING(run_id,task_id) WHERE t.run_id=? AND c.task_id IS NULL "
            "AND json_extract(t.data,'$.role')!='policy' ORDER BY t.task_id", (run_id,))]
    seen_pending = {(owner.run_id, row["task_id"]) for row, owner in pending_rows}
    historical_only = set()
    prior_pending = [*(continuation or {}).get("unsubmitted_tasks", ()),
                     *(continuation or {}).get("historical_unsubmitted_tasks", ())]
    for historical in prior_pending:
        origin_id = historical.get("origin_run_id", historical.get("source_run_id", continuation["source_run_id"]))
        original_id = historical.get("original_task_id", historical["task_id"])
        if historical.get("activation") == "historical":
            historical_only.add((origin_id, original_id))
        if (origin_id, original_id) in seen_pending:
            continue
        bindings = [db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=? AND target_id=?",
                              (identity, target)).fetchone() for identity in (run_id, origin_id)]
        if not all(bindings) or bindings[0][0] != bindings[1][0]:
            _fail("An inherited unsubmitted operation escaped the original research lineage")
        from .proposal_repository import ProposalRepository
        owner = owners.setdefault(origin_id, ProposalRepository(repo.workspace, origin_id, verify=False))
        if db.execute("SELECT 1 FROM commits WHERE run_id=? AND task_id=?", (origin_id, original_id)).fetchone():
            _fail("An inherited unsubmitted task changed after its compatible handoff")
        failure = db.execute("SELECT code FROM failures WHERE run_id=? AND task_id=?", (origin_id, original_id)).fetchone()
        pending_rows.append(({"task_id": original_id, "code": failure[0] if failure else None}, owner))
        seen_pending.add((origin_id, original_id))
    for row, pending_owner in pending_rows:
        task_id = row["task_id"]
        for table in ("tasks", "packages", "science_reads", "proposal_reads", "format_repairs", "failures", "tools"):
            rows(table, ROW_KEYS[table], " AND task_id=?", (task_id,), owner=pending_owner.run_id)
        task = pending_owner._task(db, task_id)
        from .scientific_continuation import original_actor
        inherited_actor = original_actor(pending_owner, db, task_id)
        origin, original_task = pending_owner, task
        if inherited_actor is not None:
            origin, original_task, *_ = actor(task_id, pending_owner)
            rows("failures", ROW_KEYS["failures"], " AND task_id=?", (original_task.task_id,), owner=origin.run_id)
            rows("proposal_reads", ROW_KEYS["proposal_reads"], " AND task_id=?", (original_task.task_id,), owner=origin.run_id)
        operations = rows("operations", ROW_KEYS["operations"], " AND task_id=?", (original_task.task_id,), owner=origin.run_id)
        for operation in operations:
            operation_evidence(operation)
        scope, visited = original_task.budget_scope_id, set()
        while scope:
            if scope in visited:
                _fail("Original task budget ancestry contains a cycle")
            visited.add(scope)
            budget = db.execute("SELECT * FROM scopes WHERE scope_id=?", (scope,)).fetchone()
            if budget is None or budget["campaign_id"] != info["campaign_id"]:
                _fail("An unsubmitted operation lost its original cumulative budget scope")
            key = {"scope_id": scope}
            proof[("scopes", digest(key))] = {"table": "scopes", "key": key, "row_sha256": digest(dict(budget))}
            scope = budget["parent_id"]
        item = {"task_id": task_id, "origin_run_id": origin.run_id,
            "original_task_id": original_task.task_id, "subject_id": task.subject_id, "work_kind": task.work_kind,
            "receipt_status": None, "failure_code": row["code"],
            "operation_phases": [{"operation_id": op["operation_id"], "phase": op["phase"],
                "send_count": op["send_count"], "hold_microusd": op["hold"]} for op in operations],
            "status": "not_inherited", "operation_refs": [ref("operations", {"operation_id": op["operation_id"]}) for op in operations],
            "proof_refs": [ref("tasks", {"run_id": pending_owner.run_id, "task_id": task_id})]}
        if (origin.run_id, original_task.task_id) in historical_only:
            item["activation"] = "historical"
        unsubmitted.append(item)
    for saved in db.execute("SELECT * FROM metadata WHERE key LIKE 'review-correction:%'"):
        value = json.loads(saved["value"])
        if value.get("run_id") in owners:
            key = {"key": saved["key"]}
            proof[("metadata", digest(key))] = {"table": "metadata", "key": key,
                "row_sha256": digest(dict(saved))}
    if activation is not None:
        if mode == "compatible_science":
            saved = db.execute("SELECT * FROM metadata WHERE key=?",
                               (activation["validation_scope"],)).fetchone()
            if saved is None:
                _fail("Validation continuation lost its original activation", "identity_conflict")
            key = {"key": saved["key"]}
            proof[("metadata", digest(key))] = {"table": "metadata", "key": key,
                "row_sha256": digest(dict(saved))}
    ordered_proof = sorted(proof.values(), key=lambda value: (value["table"], digest(value["key"])))
    ordered_blobs = sorted(blobs.values(), key=lambda value: (value["run_id"], value["kind"], value["sha256"]))
    row_order = {}
    for table in sorted({value["table"] for value in ordered_proof if value["key"].get("run_id") == run_id}):
        row_order[table] = [{name: row[name] for name in ROW_KEYS[table]}
            for row in db.execute("SELECT * FROM " + table + " WHERE run_id=? ORDER BY rowid", (run_id,))
            if (table, digest({name: row[name] for name in ROW_KEYS[table]})) in proof]
    all_items = [*documents, *artifacts, *reviews, *gaps, *proposal_items]
    body = {"schema_version": VERSION, "source_run_id": run_id, "target_id": target,
        "source_state": {"question_revision": question["revision"],
            "evidence_revision": question["evidence_revision"], "no_progress": question["no_progress"],
            "goal": json.loads(goals[0]["data"])},
        "compatibility_inputs": {"target_config": config.model_dump(mode="json"), "target_parser": parser.model_dump(mode="json"),
            "target_sources": targets, "source_identity": source_identity, "changes": list(changes)},
        "documents": documents, "artifacts": artifacts, "reviews": reviews, "gaps": gaps,
        "proposals": proposal_items, "unsubmitted_tasks": unsubmitted,
        "provenance_rows": ordered_proof, "blobs": ordered_blobs, "row_order": row_order,
        "source_snapshot_sha256": digest({"rows": ordered_proof, "blobs": ordered_blobs, "row_order": row_order}),
        "counts": {stage: {status: sum(item["stage"] == stage and item["status"] == status for item in all_items)
            for status in ("retained", "invalidated")} for stage in (*STAGES, "obligation")}}
    if config.scientific_coverage_contract == "edara.scientific-coverage/v1":
        from .scientific_coverage import search_catalog
        catalog = search_catalog(repo, db, target, target_config=config)
        body["exploration_preflight"] = {"contract": catalog["contract"],
            "fingerprint": catalog["fingerprint"], "scope_fingerprint": catalog["scope_fingerprint"],
            "searches": [{key: item[key] for key in ("run_id", "search_id", "proof_sha256")}
                for item in catalog["searches"]]}
    if activation is not None:
        body["activation"] = activation
    return {**body, "plan_sha256": digest(body)}
