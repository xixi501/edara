"""Compile and publish authorized scientific closures without replaying research."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from ..domain.contracts import FrameworkError
from ..domain.execution import ExperimentCommitment, ExperimentResult
from ..domain.reporting import (CompileReceipt, DeliveryFile, ReportContent,
    ReportDeliveryBinding, ResearchDeliveryManifest)
from ..domain.science import BinaryBlob, DocumentRevision
from ..domain.workspace import ScopedBlob
from ..reporting.compiler import compile_report, environment_fingerprint
from ..reporting.render import render_report
from ..runtime.ownership import own_run
from .blobs import canonical
from .report_snapshots import get_snapshot, snapshot_current
from .resources import ResourceLedger
from .science_sources import digest
from .workspace import dump


def file_record(name, raw):
    from ..reporting.export import _record
    return _record(name, raw)


def scientific_closure(repo, snapshot):
    """Only scientific references, never an entire DB or private judge request."""
    files, seen, tasks, restricted = {}, set(), set(), {}

    def blob(ref):
        if "media_type" in ref:
            typed = BinaryBlob.model_validate(ref); raw = repo.binary.get(typed); suffix = ".bin"
        else:
            typed = ScopedBlob.model_validate(ref); raw = canonical(repo.blobs.get(typed)); suffix = ".json"
        files["blobs/" + typed.sha256 + suffix] = raw

    def record(kind, identity, value):
        path = "records/" + kind + "-" + digest(identity)[:24] + ".json"
        files[path] = canonical(value)

    with repo.workspace.connection() as db:
        pending = [*(x.artifact_id for x in snapshot.dependencies), *snapshot.manifest_ids,
                   *(key for d in snapshot.disclosures for key in d.object_ids)]
        for target in snapshot.target_ids:
            record("problem", target, repo._goal(db, target))
            for gap in repo._gaps(db, target): record("gap", gap.gap_id, gap.model_dump(mode="json"))
        while pending:
            identity = pending.pop()
            if identity in seen: continue
            seen.add(identity)
            if repo._is_proposal(db, identity):
                item = repo._proposal_record(db, identity)
                record(item["kind"], identity, item); blob(item["content"]); tasks.add(item["task_id"])
                edges = [dict(row) for row in db.execute("SELECT dependency_id,kind,fingerprint FROM proposal_dependencies WHERE run_id=? AND artifact_id=? ORDER BY dependency_id,kind", (repo.run_id, identity))]
                record("dependencies", identity, edges)
                pending.extend(edge["dependency_id"] for edge in edges if edge["kind"] in {"artifact", "historical_binding"})
                if item["kind"] == "experiment_result":
                    # Preserve application bindings in the record above, while
                    # validating its separate execution contract for raw output.
                    result = ExperimentResult.model_validate({key: value for key, value in item["data"].items()
                                                              if key in ExperimentResult.model_fields})
                    blob(result.raw.model_dump(mode="json"))
                    row = db.execute("SELECT data FROM study_commitments WHERE run_id=? AND commitment_id=?", (repo.run_id, result.commitment_id)).fetchone()
                    if row is None: raise FrameworkError("unbound_commitment", "Delivery result has no execution commitment")
                    commitment = ExperimentCommitment.model_validate_json(row[0])
                    record("commitment", commitment.commitment_id, commitment.model_dump(mode="json"))
                    for key in ("candidate_id", "method_id", "plan_id", "spec_id", "analysis_spec_id", "implementation_id", "review_id"):
                        pending.append(getattr(commitment, key))
                    for resource_id in commitment.resource_ids:
                        resource = repo._resource(db, resource_id)
                        record("resource", resource_id, resource); blob(resource["content"])
                    for resource_id in commitment.evaluator_resource_ids:
                        resource = repo._resource(db, resource_id)
                        restricted[resource_id] = {"resource_id": resource_id, "content": resource["content"],
                            "visibility": "evaluator", "reason": "Evaluation-only material is outside the delivery grant",
                            "access": "Explicit evaluator authorization in the original run is required to reread this resource"}
            else:
                row = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?", (repo.run_id, identity)).fetchone()
                if row:
                    item = json.loads(row[0]); record(item["kind"], identity, item); tasks.add(item["task_id"])
                    if "content" in item: blob(item["content"])
                    for key in ("atom_id", "statement_id"):
                        if key in item["data"]: pending.append(item["data"][key])
                else:
                    row = db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, identity)).fetchone()
                    if row: tasks.add(identity)
        document_ids = {basis.data["document_id"] for basis in snapshot.basis if basis.kind == "span"}
        for identity in sorted(document_ids):
            row = db.execute("SELECT data FROM documents WHERE run_id=? AND document_id=?", (repo.run_id, identity)).fetchone()
            if row is None: raise FrameworkError("unbound_source", "Delivery source document disappeared")
            document = DocumentRevision.model_validate_json(row[0])
            record("document", identity, document.model_dump(mode="json"))
            for ref in (document.raw, document.text, document.structure): blob(ref.model_dump(mode="json"))
            source = db.execute("SELECT data FROM source_revisions WHERE run_id=? AND source_id=? AND revision=?", (repo.run_id, document.source_id, document.source_revision)).fetchone()
            record("source", document.source_id + ":" + str(document.source_revision), json.loads(source[0]))
        for basis in snapshot.basis:
            if basis.kind == "span":
                for review in basis.data.get("review", ()):
                    record("source-review", review["review_id"], review)
        accounting = []
        for identity in sorted(tasks):
            task = repo._task(db, identity)
            if task.work_kind == "external_evaluation":
                raise FrameworkError("scope_violation", "Private evaluation tasks cannot enter a research delivery")
            record("authorization", identity, task.model_dump(mode="json"))
            failures = [dict(row) for row in db.execute("SELECT code,message FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, identity))]
            if failures: record("failure", identity, failures)
            for row in db.execute("SELECT operation_id,kind,phase,send_count,hold,cost,request_ref,response_ref FROM operations WHERE run_id=? AND task_id=? ORDER BY rowid", (repo.run_id, identity)):
                value = dict(row)
                value["request_ref"] = json.loads(value["request_ref"])
                value["response_ref"] = json.loads(value["response_ref"]) if value["response_ref"] else None
                accounting.append(value)
        files["execution-provenance/" + digest(snapshot.target_ids)[:24] + ".json"] = canonical({"run_id": repo.run_id,
            "scope": "Relevant task identities, fees and original request/response hashes; raw network bodies remain in the original authorized workspace.",
            "operations": accounting})
        files["restricted-dependencies/" + digest(snapshot.target_ids)[:24] + ".json"] = canonical(list(restricted.values()))
    return files


def compile_saved(repo, report_id, sources, environment, fault=None, *, attempt=0):
    environment_hash = environment_fingerprint(environment)
    input_hash = digest({name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()})
    if type(attempt) is not int or not 0 <= attempt <= 3:
        raise FrameworkError("compile_attempt", "Compilation permits an initial attempt and at most three explicit repairs")
    def identity_for(index):
        return "compile-" + digest([repo.run_id, report_id, input_hash, environment_hash, index])[:24]
    identity = identity_for(attempt)
    with repo.workspace.connection() as db:
        row = db.execute("SELECT input_fingerprint,data FROM report_compilations WHERE run_id=? AND operation_id=?", (repo.run_id, identity)).fetchone()
        if row:
            saved = json.loads(row["data"])
            return saved["receipt"], {name: repo.binary.get(BinaryBlob.model_validate(ref)) for name, ref in saved["files"].items()}
        if attempt:
            previous = db.execute("SELECT data FROM report_compilations WHERE run_id=? AND operation_id=?",
                                  (repo.run_id, identity_for(attempt - 1))).fetchone()
            if previous is None:
                raise FrameworkError("compile_attempt", "An explicit repair requires its saved preceding compilation")
            saved = json.loads(previous[0])
            if saved["receipt"]["status"] == "succeeded":
                return saved["receipt"], {name: repo.binary.get(BinaryBlob.model_validate(ref)) for name, ref in saved["files"].items()}
    compiled = compile_report(sources, environment, repo.root / "compilation" / identity)
    refs = {name: repo.binary.put(raw, file_record(name, raw).media_type).model_dump(mode="json") for name, raw in compiled["files"].items()}
    receipt = CompileReceipt(operation_id=identity, input_sha256=compiled["input_sha256"],
        environment_sha256=environment_hash, status=compiled["status"],
        files=tuple(file_record(name, raw) for name, raw in sorted(compiled["files"].items())), diagnostic=compiled["diagnostic"])
    envelope = {"receipt": receipt.model_dump(mode="json"), "files": refs}
    with repo.workspace.transaction() as db:
        prior = db.execute("SELECT data FROM report_compilations WHERE run_id=? AND operation_id=?", (repo.run_id, identity)).fetchone()
        if prior and json.loads(prior[0]) != envelope: raise FrameworkError("identity_conflict", "Compiler receipt changed")
        db.execute("INSERT OR IGNORE INTO report_compilations VALUES (?,?,?,?)", (repo.run_id, identity, input_hash, dump(envelope)))
    if fault: fault("after_compile_saved", identity)
    return envelope["receipt"], compiled["files"]


def _publish_saved(repo, identity, saved, fault):
    """Replay the exact saved publication, including its original fee snapshot."""
    from ..reporting.export import prepare_bundle, publish_prepared_bundle
    manifest = ResearchDeliveryManifest.model_validate(saved["manifest"])
    files = {name: repo.binary.get(BinaryBlob.model_validate(ref)) for name, ref in saved["prepared_files"].items()}
    destination = Path(saved["directory"])
    prepared = prepare_bundle(destination.parent, identity, files)
    if fault: fault("before_delivery_publish", identity)
    with repo.workspace.transaction() as db:
        for binding in manifest.reports:
            snapshot = get_snapshot(repo, db, binding.snapshot_id)
            if not manifest.historical_snapshot and not snapshot_current(repo, db, snapshot):
                raise FrameworkError("stale_dependency", "Report dependencies changed before publication")
        published = publish_prepared_bundle(prepared)
        if fault: fault("after_delivery_publish", identity)
        envelope = {"manifest": saved["manifest"], "directory": saved["directory"], "publication_status": "published",
                    "published_files": [item.model_dump(mode="json") for item in published]}
        db.execute("UPDATE research_deliveries SET data=? WHERE run_id=? AND delivery_id=?",
                   (dump(envelope), repo.run_id, identity))
    return envelope


def export_delivery(repo, output_root: Path, environment: dict, *, target_ids=None, historical=False, fault=None, compile_attempt=0):
    from ..reporting.export import verify_bundle
    if type(compile_attempt) is not int or not 0 <= compile_attempt <= 3:
        raise FrameworkError("compile_attempt", "Choose an explicit compilation attempt from zero through three")
    if not getattr(repo, "reporting", False):
        raise FrameworkError("report_missing", "This run has no authorized reporting workflow")
    with own_run(repo.root):
        repo.verify_source_version()
        entries = []
        with repo.workspace.connection() as db:
            targets = tuple(target_ids or (r[0] for r in db.execute("SELECT target_id FROM questions WHERE run_id=? ORDER BY target_id", (repo.run_id,))))
            for target in targets:
                session = repo._report_session(db, target)
                if session is None: raise FrameworkError("report_missing", "A requested target has no frozen report snapshot")
                snapshot = get_snapshot(repo, db, session["snapshot_id"])
                if not historical and not snapshot_current(repo, db, snapshot):
                    raise FrameworkError("stale_dependency", "Current delivery requires current report evidence")
                author = repo._report_record(db, session["report_id"]) if session.get("report_id") else None
                review = repo._report_record(db, session["review_id"]) if session.get("review_id") else None
                entries.append((target, snapshot, author, review))
        selected = [(target, snap.snapshot_id, author["artifact_id"] if author else None, review["artifact_id"] if review else None)
                    for target, snap, author, review in entries]
        fingerprint = digest([selected, environment_fingerprint(environment), historical, compile_attempt])
        identity = "delivery-" + digest([repo.run_id, fingerprint])[:24]
        with repo.workspace.connection() as db:
            old = db.execute("SELECT data FROM research_deliveries WHERE run_id=? AND delivery_id=?", (repo.run_id, identity)).fetchone()
            if old:
                saved = json.loads(old[0])
                if "published_files" in saved:
                    actual = verify_bundle(Path(saved["directory"]))
                    if [f.model_dump(mode="json") for f in actual] != saved["published_files"]:
                        raise FrameworkError("corrupt_state", "Published delivery no longer matches its receipt")
                    return saved
                return _publish_saved(repo, identity, saved, fault)
        files, bindings, states = {}, [], {}
        for target, snapshot, author, review in entries:
            prefix = "reports/" + digest(target)[:12] + "/"
            files[prefix + "snapshot.json"] = canonical(snapshot.model_dump(mode="json"))
            states.update(snapshot.scientific_states)
            for name, raw in scientific_closure(repo, snapshot).items():
                if name in files and files[name] != raw: raise FrameworkError("identity_conflict", "Scientific closure collided")
                files[name] = raw
            verdict = review["draft"]["review"]["verdict"] if review else "not_reviewed"
            compile_status = "not_run"
            if author:
                content = ReportContent.model_validate(author["draft"]["content"])
                sources = render_report(snapshot, content)
                mapping = json.loads(sources["claim-evidence.json"])
                identities = {claim["key"]: claim["claim_id"] for claim in author["claims"]}
                for claim in mapping["claims"]: claim["claim_id"] = identities[claim["key"]]
                mapping["claim_bindings"] = author["bindings"]
                sources["claim-evidence.json"] = canonical(mapping)
                files.update({prefix + name: raw for name, raw in sources.items()})
                files[prefix + "report.json"] = canonical(author)
                if review: files[prefix + "review.json"] = canonical(review)
                if verdict == "accepted":
                    receipt, outputs = compile_saved(repo, author["artifact_id"], sources, environment, fault, attempt=compile_attempt)
                    compile_status = receipt["status"]
                    files.update({prefix + name: raw for name, raw in outputs.items()})
                    files[prefix + "compile-receipt.json"] = canonical(receipt)
            bindings.append(ReportDeliveryBinding(target_id=target, snapshot_id=snapshot.snapshot_id,
                report_id=author["artifact_id"] if author else None, report_review_id=review["artifact_id"] if review else None,
                document_review=verdict, compile_status=compile_status))
        complete = all(b.document_review == "accepted" and b.compile_status == "succeeded" for b in bindings)
        review_state = next((v for v in ("not_reviewed", "insufficient", "rejected") if any(b.document_review == v for b in bindings)), "accepted")
        compilation_state = "succeeded" if all(b.compile_status == "succeeded" for b in bindings) else "failed" if any(b.compile_status == "failed" for b in bindings) else "not_run"
        files["REPRODUCE.md"] = ("# Frozen research delivery\n\nAll statements refer to the saved report snapshots. "
            "A complete document does not prove the scientific hypothesis.\n\n"
            "Verify bundle-inventory.json against every file. The scientific records and original PDF/result blobs "
            "are included; raw network transactions remain in the original authorized workspace and are identified by hash. "
            "Evaluation-only resources listed under restricted-dependencies are withheld. Without separate access to those "
            "resources, this package can verify the frozen verification records but cannot independently recompute every result. "
            "Re-execution requires the exact source/runtime fingerprint and separately prepared pinned resources; "
            "verification and report export must not restart scientific experiments.\n").encode()
        from ..version import _runtime_dependencies
        import sys
        package = Path(__file__).resolve().parents[1]
        files["runtime-environment.json"] = canonical({"source_version": entries[0][1].source_version,
            "python": list(sys.version_info[:3]), "dependencies": _runtime_dependencies(),
            "source_files": {path.relative_to(package.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted([*package.rglob("*.py"), *(package.parent / name for name in ("artifacts.py", "errors.py", "path_utils.py"))])},
            "boundary": "Experiment implementation source is included as scientific artifacts. Framework source hashes identify the matching installed package."})
        files["compiler-environment.json"] = canonical(environment)
        with repo.workspace.connection() as db:
            info = repo._info(db)
            all_targets = {row[0] for row in db.execute("SELECT target_id FROM questions WHERE run_id=?", (repo.run_id,))}
            files["execution-status.json"] = canonical({"run_id": repo.run_id, "stopped": bool(info["stopped"]),
                "stop_reason": info["stop_reason"] if set(targets) == all_targets else None,
                "reason_scope": "entire run" if set(targets) == all_targets else "Global multi-target reason omitted from this scoped delivery"})
        manifest = ResearchDeliveryManifest(run_id=repo.run_id, delivery_id=identity, reports=tuple(bindings),
            scientific_states=states, document_review=review_state, compile_status=compilation_state,
            delivery_status="complete" if complete else "incomplete", historical_snapshot=historical,
            files=tuple(file_record(name, raw) for name, raw in sorted(files.items())),
            source_version=entries[0][1].source_version, accounting=ResourceLedger(repo).summary())
        files["delivery-manifest.json"] = canonical(manifest.model_dump(mode="json"))
        saved = {"manifest": manifest.model_dump(mode="json"), "directory": str(Path(output_root).resolve() / identity), "publication_status": "prepared",
                 "prepared_files": {name: repo.binary.put(raw, file_record(name, raw).media_type).model_dump(mode="json")
                                    for name, raw in files.items()}}
        with repo.workspace.transaction() as db:
            for _, snapshot, _, _ in entries:
                if not historical and not snapshot_current(repo, db, snapshot):
                    raise FrameworkError("stale_dependency", "Report dependencies changed while rendering or compiling")
            db.execute("INSERT INTO research_deliveries VALUES (?,?,?,?)", (repo.run_id, identity, fingerprint, dump(saved)))
        return _publish_saved(repo, identity, saved, fault)
