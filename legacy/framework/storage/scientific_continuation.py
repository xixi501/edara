"""Project proven scientific facts inside the existing new-run transaction.

The projection is neither an execution nor a scientific verdict. Original
actors, responses, readings and fees remain owned by their source runs.
"""
from __future__ import annotations

from collections import defaultdict
import json

from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.proposal import PROPOSAL_KINDS, ProposalTaskPackage
from ..domain.science import BinaryBlob, DocumentRevision, EvidenceGap, Source, TaskPackage
from ..domain.workspace import ScopedBlob, Task
from .binary import BinaryBlobs
from .run_repository import RunBlobs
from .science_sources import digest
from .workspace import dump


VERSION = "edara.scientific-continuation/v1"
IMMUTABLE_PROJECTIONS = frozenset({
    "tasks", "packages", "commits", "science_commits", "documents", "document_receipts",
    "source_revisions", "source_aliases", "science_artifacts", "artifact_targets", "artifact_tasks",
    "science_reviews", "extraction_documents", "proposal_artifacts", "proposal_dependencies", "proposal_commits",
})


def activates_stage(plan, stage):
    """One projection rule shared by application and zero-send presentation."""
    return ((plan.get("activation") or {}).get("mode") != "materials_only_validation"
            or stage in {"parsed", "problem_anchor"})


def activation_counts(plan):
    """Count this source plan's activation, not all ancestral scientific work."""
    result = {}
    for group in ("documents", "artifacts", "reviews", "gaps", "proposals"):
        for item in plan.get(group, ()):
            stage = item["stage"]
            counts = result.setdefault(stage, {"active": 0, "historical": 0, "invalidated": 0})
            status = ("historical" if not activates_stage(plan, stage) else
                      "active" if item["status"] == "retained" else "invalidated")
            counts[status] += 1
    return result


def _key(run_id):
    return "scientific-continuation:" + run_id


def _manifest(repo, db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (_key(repo.run_id),)).fetchone()
    if row is None:
        return None
    link = json.loads(row[0])
    value = repo.blobs.get(ScopedBlob.model_validate(link["manifest"]))
    if (value.get("schema_version") != VERSION or value.get("run_id") != repo.run_id
            or value.get("plan_sha256") != link.get("plan_sha256")
            or value.get("source_run_id") != link.get("source_run_id")):
        raise FrameworkError("identity_conflict", "Scientific continuation manifest lost its exact binding")
    return value


def _row(db, proof):
    from .continuation_compatibility import ROW_KEYS
    table, key = proof["table"], proof["key"]
    if table not in ROW_KEYS or set(key) != set(ROW_KEYS[table]):
        raise FrameworkError("identity_conflict", "Continuation row proof has an unsupported identity")
    names = ROW_KEYS[table]
    row = db.execute("SELECT * FROM " + table + " WHERE " + " AND ".join(name + "=?" for name in names),
                     tuple(key[name] for name in names)).fetchone()
    if row is None or digest(dict(row)) != proof["row_sha256"]:
        raise FrameworkError("continuation_snapshot_changed", "A proven scientific continuation row changed: " + table)
    return dict(row)


def _origin_repo(repo, run_id):
    from .proposal_repository import ProposalRepository
    return ProposalRepository(repo.workspace, run_id, verify=False)


def original_actor(repo, db, task_id, _seen=None):
    """Return the real actor behind a cancelled projection, never a new read grant."""
    manifest = _manifest(repo, db)
    actor = (manifest or {}).get("actors", {}).get(task_id)
    if actor is None:
        return None
    seen = set() if _seen is None else set(_seen)
    identity = repo.run_id, task_id
    if identity in seen:
        raise FrameworkError("identity_conflict", "Scientific continuation actor provenance contains a cycle")
    seen.add(identity)
    for proof in actor["projected_rows"]:
        _row(db, proof)
    source = _origin_repo(repo, manifest["source_run_id"])
    for proof in actor["original_rows"]:
        _row(db, proof)
    prior = original_actor(source, db, actor["original_task_id"], seen)
    return prior or (source, actor["original_task_id"])


def inherited_reads(repo, db, target_id):
    """Run-wide coverage provenance, explicitly not the new task's reading set."""
    manifest = _manifest(repo, db)
    if manifest is None or manifest["target_id"] != target_id:
        return ()
    return tuple(manifest["retained_readings"])


def invalidated_artifact(repo, db, artifact_id):
    manifest = _manifest(repo, db)
    return bool(manifest and artifact_id in manifest["invalidated_artifact_ids"])


def inherited_author_report(repo, db, task_id):
    resolved = original_actor(repo, db, task_id)
    if resolved is None:
        return None
    source, original_id = resolved
    task = source._task(db, original_id)
    if task.role != "evidence" or task.work_kind not in {"acquire", "extract"}:
        raise FrameworkError("identity_conflict", "Inherited author explanation has no original evidence author")
    row = db.execute("SELECT * FROM commits WHERE run_id=? AND task_id=?", (source.run_id, original_id)).fetchone()
    if row is None:
        return None
    receipt = json.loads(row["data"])
    body = source.blobs.get(ScopedBlob.model_validate(receipt["content"]))
    return {"task_id": task_id, "source_run_id": source.run_id, "original_task_id": original_id,
        "original_receipt_id": row["commit_id"], "original_receipt_sha256": digest(dict(row)),
        "report": body["text"],
        "meaning": "Retained original author explanation; no author execution occurred in this run. "
                   "This is working context, not an independent scientific verdict."}


def inherited_source_review(repo, db, review_id):
    """Recover an original objection even when its current eligibility expired."""
    manifest = _manifest(repo, db)
    item = (manifest or {}).get("original_reviews", {}).get(review_id)
    if item is None:
        return None
    row = _row(db, item["proof"])
    return {**json.loads(row["data"]), "continuation_provenance": {
        "source_run_id": manifest["source_run_id"], "original_review_id": review_id,
        "plan_sha256": manifest["plan_sha256"], "eligible": item["status"] == "retained",
        "meaning": "Original scientific judgment and objection; not a new review or a new task reading."}}


def verify_continuation(repo, db, expected):
    """Verify an applied plan and its immutable projection without replaying work.

``expected`` is the complete sealed plan or its semantic ``plan_sha256``.
Mutable catalogues, heads, gaps and new appended results may legitimately
advance; an inherited scientific row or frozen provenance actor may not change.
"""
    manifest = _manifest(repo, db)
    if manifest is None:
        raise FrameworkError("identity_conflict", "The run has no applied scientific continuation")
    plan = repo.blobs.get(ScopedBlob.model_validate(manifest["plan"]))
    checksum = digest({key: value for key, value in plan.items() if key != "plan_sha256"})
    expected_hash = expected.get("plan_sha256") if isinstance(expected, dict) else expected
    if (checksum != plan.get("plan_sha256") or checksum != manifest["plan_sha256"] or checksum != expected_hash
            or plan.get("source_run_id") != manifest["source_run_id"]
            or plan.get("target_id") != manifest["target_id"]
            or isinstance(expected, dict) and plan != expected):
        raise FrameworkError("identity_conflict", "Applied scientific continuation differs from its sealed plan")
    for proof in manifest["projected_rows"]:
        if proof["table"] not in IMMUTABLE_PROJECTIONS:
            continue
        row = _row(db, proof)
        if proof["table"] == "documents":
            document = DocumentRevision.model_validate_json(row["data"])
            repo.binary.get(document.raw)
            repo.blobs.get(document.text)
            repo.blobs.get(document.structure)
        elif proof["table"] == "proposal_artifacts":
            value = json.loads(row["data"])
            if repo.blobs.get(ScopedBlob.model_validate(value["content"])) != value["data"]:
                raise FrameworkError("identity_conflict", "Inherited proposal content differs from its exact version")
    return manifest


def apply_continuation(repo, db, plan):
    """Apply an exact sealed plan atomically with the existing create/bind work."""
    from .continuation_compatibility import VERSION as PLAN_VERSION, ROW_KEYS, plan_continuation
    if not db.in_transaction:
        raise FrameworkError("continuation_snapshot_required", "Continuation needs the caller's create transaction")
    if (not isinstance(plan, dict) or plan.get("schema_version") != PLAN_VERSION
            or plan.get("plan_sha256") != digest({key: value for key, value in plan.items() if key != "plan_sha256"})
            or plan.get("source_run_id") == repo.run_id):
        raise FrameworkError("identity_conflict", "Scientific continuation plan has a different identity")
    existing = _manifest(repo, db)
    if existing is not None:
        if (existing["source_run_id"], existing["plan_sha256"]) != (plan["source_run_id"], plan["plan_sha256"]):
            raise FrameworkError("identity_conflict", "A run cannot replace its scientific continuation")
        return verify_continuation(repo, db, plan)
    source = _origin_repo(repo, plan["source_run_id"])
    if plan_continuation(source, db, **plan["compatibility_inputs"]) != plan:
        raise FrameworkError("continuation_snapshot_changed", "Scientific facts changed after continuation preparation")
    binding = db.execute("SELECT predecessor_run_id FROM research_run_bindings WHERE run_id=? AND target_id=?",
                         (repo.run_id, plan["target_id"])).fetchone()
    if binding is None or binding[0] != source.run_id:
        raise FrameworkError("identity_conflict", "Continuation differs from the run's admitted predecessor")
    if source._info(db)["campaign_id"] != repo._info(db)["campaign_id"]:
        raise FrameworkError("identity_conflict", "Continuation cannot move scientific work between budgets")
    if db.execute("SELECT 1 FROM operations WHERE run_id=?", (repo.run_id,)).fetchone():
        raise FrameworkError("identity_conflict", "Scientific continuation must precede new research calls")
    if db.execute("SELECT 1 FROM science_artifacts WHERE run_id=?", (repo.run_id,)).fetchone():
        raise FrameworkError("identity_conflict", "Continuation cannot overlay existing scientific results")
    predecessor = db.execute("SELECT binding_kind,lineage_id FROM research_run_bindings WHERE run_id=? AND target_id=?",
                             (source.run_id, plan["target_id"])).fetchone()
    current = db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=? AND target_id=?",
                        (repo.run_id, plan["target_id"])).fetchone()
    if predecessor is None or predecessor["lineage_id"] != current[0]:
        raise FrameworkError("identity_conflict", "Scientific predecessor belongs to a different research lineage")
    if predecessor["binding_kind"] == "current":
        db.execute("UPDATE research_run_bindings SET binding_kind='historical' WHERE run_id=? AND target_id=?",
                   (source.run_id, plan["target_id"]))

    rows, proven_readings = defaultdict(list), []
    for proof in plan["provenance_rows"]:
        value = _row(db, proof)
        if value.get("run_id") == source.run_id:
            rows[proof["table"]].append(value)
        if proof["table"] == "science_reads":
            proven_readings.append(json.loads(value["data"]))
    for table, order in plan["row_order"].items():
        positions = {digest(key): ordinal for ordinal, key in enumerate(order)}
        if table in rows:
            keys = ROW_KEYS[table]
            if any(digest({key: row[key] for key in keys}) not in positions for row in rows[table]):
                raise FrameworkError("identity_conflict", "A scientific projection row lost its original order")
            rows[table].sort(key=lambda row: positions[digest({key: row[key] for key in keys})])
    activation = plan.get("activation")
    materials_only = bool(activation and activation["mode"] == "materials_only_validation")
    documents = {item["original_id"]: item for item in plan["documents"]}
    artifacts = {item["original_id"]: item for item in plan["artifacts"] if activates_stage(plan, item["stage"])}
    proposals = {item["original_id"]: item for item in plan.get("proposals", ())
                 if activates_stage(plan, item["stage"])}
    reviews = {item["original_id"]: item for item in plan["reviews"]}
    active_docs = {key for key, item in documents.items() if item["status"] == "retained"}
    actor_ids = ({row["task_id"] for row in rows["science_artifacts"]} | {
        row["task_id"] for row in rows["science_reviews"]} | {row["task_id"] for row in rows["artifact_tasks"]} | {
        row["task_id"] for row in rows["extraction_documents"]} if not materials_only else set()) | {
        row["task_id"] for row in rows["proposal_artifacts"] if row["artifact_id"] in proposals}
    actor_map = {identity: repo.run_id + ":inherited:" + digest([source.run_id, identity])[:24]
                 for identity in sorted(actor_ids)}
    manifest = {"schema_version": VERSION, "run_id": repo.run_id, "source_run_id": source.run_id,
        "target_id": plan["target_id"], "plan_sha256": plan["plan_sha256"],
        "plan": repo.blobs.put(plan).model_dump(mode="json"), "actors": {}, "original_reviews": {},
        "original_proposals": {},
        "invalidated_artifact_ids": sorted(key for key, item in artifacts.items() if item["status"] != "retained"),
        "invalidated_document_ids": sorted(set(documents) - active_docs),
        "retained_readings": [], "unsubmitted_tasks": [
            {"source_run_id": source.run_id, **item} for item in plan.get("unsubmitted_tasks", [])
            if not materials_only and item.get("activation") != "historical"],
        "id_map": {"sources": {}, "documents": {}, "spans": {}, "artifacts": {}, "reviews": {},
                   "proposals": {}, "gaps": {}, "actors": actor_map}, "projected_rows": []}
    if activation is not None:
        manifest["activation"] = activation
    historical_pending = [{"source_run_id": source.run_id, **item, "activation": "historical"}
                          for item in plan.get("unsubmitted_tasks", [])
                          if materials_only or item.get("activation") == "historical"]
    if historical_pending:
        manifest["historical_unsubmitted_tasks"] = historical_pending

    def put(table, value, *, actor=None):
        # Table and columns are an internal fixed projection, never SQL supplied
        # by a plan. Each inserted row has a content-bound projection receipt.
        if table not in ROW_KEYS:
            raise FrameworkError("identity_conflict", "Unsupported scientific projection table")
        columns = list(value)
        db.execute("INSERT INTO " + table + " (" + ",".join(columns) + ") VALUES (" +
                   ",".join("?" for _ in columns) + ")", tuple(value[key] for key in columns))
        proof = {"table": table, "key": {key: value[key] for key in ROW_KEYS[table]}, "row_sha256": digest(value)}
        manifest["projected_rows"].append(proof)
        if actor:
            manifest["actors"][actor]["projected_rows"].append(proof)

    def local_blob(value, *, binary=False):
        original = (BinaryBlob if binary else ScopedBlob).model_validate(value)
        # Source provenance can itself be projected. The actual CAS owner is
        # explicit and remains subject to its immutable size/hash check.
        owner = (BinaryBlobs if binary else RunBlobs)(repo.workspace.root / "runs" / original.run_id / "blobs", original.run_id)
        content = owner.get(original)
        return (repo.binary.put(content, original.media_type) if binary else repo.blobs.put(content)).model_dump(mode="json")

    # Original actors are local FK/index handles only. They are not runnable
    # author/reviewer grants, and their genuine reads are never copied to the
    # new run's science_reads table.
    for row in rows["tasks"]:
        if row["task_id"] not in actor_map:
            continue
        identity = actor_map[row["task_id"]]
        original = Task.model_validate_json(row["data"])
        projected = original.model_copy(update={"run_id": repo.run_id, "task_id": identity,
            "package_id": identity + ":package", "allowed_capabilities": (),
            "budget_scope_id": repo.run_id + ":target:" + plan["target_id"],
            "resources": ResourceScope(max_model_calls=1, max_tool_calls=1,
                provider_mode=original.resources.provider_mode, budget_usd=0)})
        manifest["actors"][identity] = {"original_task_id": row["task_id"],
            "meaning": "Cancelled provenance actor; no execution, reading or sending authority.",
            "original_rows": [proof for proof in plan["provenance_rows"] if proof["table"] in {
                "tasks", "packages", "commits", "science_commits", "proposal_commits"}
                and _row(db, proof).get("task_id") == row["task_id"]],
            "projected_rows": []}
        put("tasks", {"run_id": repo.run_id, "task_id": identity, "data": dump(projected), "cancelled": 1}, actor=identity)
    for row in rows["packages"]:
        if row["task_id"] in actor_map:
            identity = actor_map[row["task_id"]]
            original_task = source._task(db, row["task_id"])
            package_type = ProposalTaskPackage if original_task.work_kind in PROPOSAL_KINDS else TaskPackage
            package = package_type.model_validate_json(row["data"]).model_copy(update={
                "run_id": repo.run_id, "task_id": identity, "package_id": identity + ":package"})
            put("packages", {"run_id": repo.run_id, "package_id": package.package_id,
                "task_id": identity, "data": dump(package)}, actor=identity)
    for row in rows["commits"]:
        if row["task_id"] in actor_map:
            identity = actor_map[row["task_id"]]
            receipt = json.loads(row["data"])
            # Keep the original receipt's actor/run and exact verdict payload.
            # This local index exists for historical context, not new execution.
            put("commits", {**row, "run_id": repo.run_id, "task_id": identity,
                "commit_id": identity + ":receipt", "data": dump(receipt)}, actor=identity)
    for row in rows["science_commits"]:
        if row["task_id"] in actor_map:
            identity = actor_map[row["task_id"]]
            put("science_commits", {**row, "run_id": repo.run_id, "task_id": identity}, actor=identity)
    for row in rows["proposal_commits"]:
        if row["task_id"] in actor_map:
            identity = actor_map[row["task_id"]]
            put("proposal_commits", {**row, "run_id": repo.run_id, "task_id": identity}, actor=identity)

    for row in rows["sources"]:
        value = Source.model_validate_json(row["data"]).model_copy(update={"run_id": repo.run_id})
        put("sources", {**row, "run_id": repo.run_id, "data": dump(value)})
        manifest["id_map"]["sources"][row["source_id"]] = row["source_id"]
    for table in ("source_revisions", "source_aliases", "source_targets"):
        for row in rows[table]:
            value = {**row, "run_id": repo.run_id}
            if table == "source_revisions":
                value["data"] = dump(Source.model_validate_json(row["data"]).model_copy(update={"run_id": repo.run_id}))
            put(table, value)
    for row in rows["documents"]:
        document = DocumentRevision.model_validate_json(row["data"])
        value = document.model_dump(mode="json")
        value.update(run_id=repo.run_id, raw=local_blob(value["raw"], binary=True),
                     text=local_blob(value["text"]), structure=local_blob(value["structure"]))
        for span in value["spans"]:
            span["run_id"] = repo.run_id
            manifest["id_map"]["spans"][span["span_id"]] = span["span_id"]
        put("documents", {**row, "run_id": repo.run_id, "data": dump(DocumentRevision.model_validate(value))})
        manifest["id_map"]["documents"][document.document_id] = document.document_id
    for row in rows["document_heads"]:
        if row["document_id"] in active_docs:
            put("document_heads", {**row, "run_id": repo.run_id})
    for row in rows["document_receipts"]:
        put("document_receipts", {**row, "run_id": repo.run_id})
    from .user_materials import initialize_continuation_materials
    initialize_continuation_materials(repo, db, plan)

    for row in rows["science_artifacts"]:
        if row["artifact_id"] not in artifacts:
            continue
        value = json.loads(row["data"])
        item = artifacts[row["artifact_id"]]
        value["task_id"] = actor_map[row["task_id"]]
        value["continuation_provenance"] = {"source_run_id": source.run_id, "original_task_id": row["task_id"],
            "original_artifact_id": row["artifact_id"], "plan_sha256": plan["plan_sha256"], "status": item["status"],
            "meaning": "Retained scientific content and original dependencies; not authored in this run."}
        put("science_artifacts", {**row, "run_id": repo.run_id, "task_id": value["task_id"], "data": dump(value)})
        manifest["id_map"]["artifacts"][row["artifact_id"]] = row["artifact_id"]
    for row in rows["artifact_targets"]:
        if row["artifact_id"] in artifacts:
            put("artifact_targets", {**row, "run_id": repo.run_id})
    for row in rows["artifact_tasks"]:
        if row["artifact_id"] in artifacts:
            put("artifact_tasks", {**row, "run_id": repo.run_id, "task_id": actor_map[row["task_id"]]})
    for item in (() if materials_only else plan["reviews"]):
        manifest["original_reviews"][item["original_id"]] = {"status": item["status"],
            "proof": next(proof for proof in item["proof_refs"] if proof["table"] == "science_reviews")}
        manifest["id_map"]["reviews"][item["original_id"]] = item["original_id"]
    for row in rows["science_reviews"]:
        item = reviews[row["review_id"]]
        if not materials_only and item["status"] == "retained":
            put("science_reviews", {**row, "run_id": repo.run_id, "task_id": actor_map[row["task_id"]]})
    for row in rows["extraction_documents"]:
        # A changed object/source reopens only its affected document frontier.
        affected = any(item["status"] != "retained" and row["document_id"] in item["dependencies"]
                       for item in plan["artifacts"])
        if not materials_only and row["document_id"] in active_docs and not affected:
            put("extraction_documents", {**row, "run_id": repo.run_id, "task_id": actor_map[row["task_id"]]})

    # The public question and the original subject identities are control
    # authorization, not generated scientific results. In particular, an
    # unknown candidate operation must retain its exact subject after a
    # materials-only activation instead of receiving a new candidate slot.
    goal = plan["source_state"]["goal"]
    db.execute("UPDATE proposal_goals SET lineage_id=?,data=? WHERE run_id=? AND target_id=?",
               (goal["lineage_id"], dump(goal), repo.run_id, plan["target_id"]))
    if proposals:
        # create_proposal_run has only installed its fresh problem anchor at
        # this point. Replace that initialization inside the same transaction;
        # no existing execution or scientific version may be overlaid.
        fresh = list(db.execute("SELECT kind,task_id FROM proposal_artifacts WHERE run_id=?", (repo.run_id,)))
        if any(row["kind"] != "problem_anchor" or row["task_id"] != repo.run_id + ":policy" for row in fresh):
            raise FrameworkError("identity_conflict", "Continuation cannot overlay an existing proposal execution")
        for table in ("proposal_heads", "proposal_dependencies", "proposal_invalidations", "proposal_artifacts"):
            db.execute("DELETE FROM " + table + " WHERE run_id=?", (repo.run_id,))
        for row in rows["proposal_artifacts"]:
            identity = row["artifact_id"]
            if identity not in proposals:
                continue
            item = proposals[identity]
            value = json.loads(row["data"])
            value.update(task_id=actor_map[row["task_id"]], content=local_blob(value["content"]))
            value["continuation_provenance"] = {"source_run_id": source.run_id,
                "original_task_id": row["task_id"], "original_artifact_id": identity,
                "plan_sha256": plan["plan_sha256"], "status": item["status"],
                "meaning": "Original exact proposal version; no new author execution or scientific acceptance."}
            put("proposal_artifacts", {**row, "run_id": repo.run_id, "task_id": value["task_id"], "data": dump(value)})
            manifest["id_map"]["proposals"][identity] = identity
            manifest["original_proposals"][identity] = {"status": item["status"],
                "proof": next(proof for proof in item["proof_refs"] if proof["table"] == "proposal_artifacts")}
        for table in ("proposal_dependencies", "proposal_invalidations", "proposal_heads"):
            for row in rows[table]:
                if row["artifact_id"] not in proposals:
                    continue
                if table == "proposal_heads" and proposals[row["artifact_id"]]["status"] != "retained":
                    continue
                put(table, {**row, "run_id": repo.run_id})

    db.execute("DELETE FROM science_gaps WHERE run_id=? AND target_id=?", (repo.run_id, plan["target_id"]))
    gaps = {item["original_id"]: item for item in plan["gaps"]}
    for row in rows["science_gaps"]:
        if materials_only:
            continue
        gap = EvidenceGap.model_validate_json(row["data"])
        if gaps[row["gap_id"]]["status"] != "retained" and gap.status == "resolved":
            gap = gap.model_copy(update={"status": "open", "resolution_id": None})
        put("science_gaps", {**row, "run_id": repo.run_id, "data": dump(gap)})
        manifest["id_map"]["gaps"][row["gap_id"]] = row["gap_id"]
    state = plan["source_state"]
    db.execute("UPDATE questions SET revision=?,evidence_revision=?,no_progress=? WHERE run_id=? AND target_id=?",
        (state["question_revision"], state["evidence_revision"], state["no_progress"], repo.run_id, plan["target_id"]))
    retained = {}
    for reading in (() if materials_only else proven_readings):
        if reading["document_id"] in active_docs:
            retained[digest(reading)] = reading
    manifest["retained_readings"] = [retained[key] for key in sorted(retained)]
    if activation is not None:
        from .scientific_validation import register_activation
        register_activation(repo, db, source, plan["compatibility_inputs"]["target_config"], activation)
    final_rows = []
    for proof in manifest["projected_rows"]:
        # Registering the explicit target papers may extend a source catalogue
        # or withdraw the old provided-source target link. These are native
        # preparation facts; the sealed plan still preserves the exact origin.
        if proof["table"] in {"sources", "source_targets"}:
            names = ROW_KEYS[proof["table"]]
            current = db.execute("SELECT * FROM " + proof["table"] + " WHERE " +
                " AND ".join(name + "=?" for name in names), tuple(proof["key"][name] for name in names)).fetchone()
            if current is None and proof["table"] == "source_targets":
                continue
            if current is None:
                raise FrameworkError("identity_conflict", "Continuation lost an original source catalogue")
            proof = {**proof, "row_sha256": digest(dict(current))}
        else:
            _row(db, proof)
        final_rows.append(proof)
    manifest["projected_rows"] = final_rows
    reference = repo.blobs.put(manifest)
    db.execute("INSERT INTO metadata VALUES (?,?)", (_key(repo.run_id), dump({"schema_version": VERSION,
        "source_run_id": source.run_id, "plan_sha256": plan["plan_sha256"], "manifest": reference.model_dump(mode="json")})))
    return manifest
