"""One transaction validates dependencies, submits scientific content and consumes responses."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
from ..domain.science import ScienceResult, ReviewRecord, DocumentRevision, EvidenceGap
from ..domain.workspace import Receipt, ReceiptItem, ScopedBlob
from .science_sources import digest
from .run_repository import dump


def extraction_modules(repo, db, target_id):
    """Current author declarations, never an independent coverage verdict."""
    if json.loads(repo._question(db, target_id)["data"]).get("scientific_coverage_contract") != SCIENTIFIC_COVERAGE_CONTRACT:
        return []
    documents = {doc.document_id: doc for doc in repo._target_documents(db, target_id)}
    latest = {}
    rows = db.execute("SELECT m.value,t.task_id FROM metadata m JOIN tasks t "
        "ON m.key='extraction-coverage:'||t.task_id WHERE t.run_id=? "
        "AND json_extract(t.data,'$.target_id')=? ORDER BY t.rowid", (repo.run_id, target_id))
    for row in rows:
        value = json.loads(row["value"])
        if (value.get("schema_version") != SCIENTIFIC_COVERAGE_CONTRACT or value.get("run_id") != repo.run_id
                or value.get("task_id") != row["task_id"] or value.get("target_id") != target_id):
            raise FrameworkError("identity_conflict", "Extraction coverage lost its original task binding")
        for item in value["modules"]:
            if item.get("coverage_sha256") != digest({key: field for key, field in item.items() if key != "coverage_sha256"}):
                raise FrameworkError("identity_conflict", "Extraction module receipt changed")
            document = documents.get(item["document_id"])
            if document is None or item["document_fingerprint"] != digest(document.model_dump(mode="json")):
                continue  # Preserve historical declarations without accepting stale source versions.
            latest[(item["source_id"], item["document_id"], item["module_id"])] = item
    return [latest[key] for key in sorted(latest)]


def verify_extraction_module(repo, db, item):
    """Verify a frozen author receipt without requiring it to remain latest."""
    if item.get("coverage_sha256") != digest({key: value for key, value in item.items() if key != "coverage_sha256"}):
        raise FrameworkError("identity_conflict", "Frozen extraction module changed")
    saved = db.execute("SELECT value FROM metadata WHERE key=?", ("extraction-coverage:" + item["author_task_id"],)).fetchone()
    row = db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?",
                     (repo.run_id, item["author_task_id"])).fetchone()
    if saved is None or row is None or item not in json.loads(saved[0])["modules"]:
        raise FrameworkError("identity_conflict", "Frozen extraction module lacks its original author receipt")
    receipt = Receipt.model_validate_json(row[0])
    if (receipt.commit_id != item["receipt_id"] or receipt.content.model_dump(mode="json") != item["receipt_content"]
            or receipt.status not in {"recorded", "partial"}):
        raise FrameworkError("identity_conflict", "Frozen extraction module differs from its committed receipt")
    key = f"module:{item['source_id']}:{item['module_id']}"
    entries = [entry for entry in receipt.items if entry.key == key and entry.status == "recorded" and entry.detail is not None]
    try:
        binding = json.loads(entries[0].detail) if len(entries) == 1 else None
    except (TypeError, ValueError):
        binding = None
    if binding != {"author_status": item["status"], "coverage_sha256": item["coverage_sha256"],
                   "independently_accepted": False}:
        raise FrameworkError("identity_conflict", "Frozen extraction module differs from its original committed coverage binding")
    draft = repo.blobs.get(receipt.content)
    declaration = next((module for module in draft.get("extraction_coverage") or ()
        if (module["source_id"], module["document_id"], module["module_id"]) ==
           (item["source_id"], item["document_id"], item["module_id"])), None)
    if declaration is None or any(declaration[key] != item[key] for key in (
            "source_id", "document_id", "module_id", "module_kind", "status", "reason", "span_ids")):
        raise FrameworkError("identity_conflict", "Frozen extraction module does not match the saved author's declaration")
    document_row = db.execute("SELECT data FROM documents WHERE run_id=? AND document_id=?",
                              (repo.run_id, item["document_id"])).fetchone()
    document = DocumentRevision.model_validate_json(document_row[0]) if document_row else None
    if document is None or digest(document.model_dump(mode="json")) != item["document_fingerprint"]:
        raise FrameworkError("identity_conflict", "Frozen extraction module lost its exact document version")
    spans = {span.span_id: span for span in document.spans}
    if (not set(item["span_ids"]) <= spans.keys() or item["source_references"] !=
            [spans[key].model_dump(mode="json") for key in item["span_ids"]]):
        raise FrameworkError("identity_conflict", "Frozen extraction module source references changed")
    reads = {read.span_id: read for read in repo._science_reads(db, item["author_task_id"])}
    if any(key not in reads or reads[key].document_id != document.document_id
           or reads[key].text_sha256 != spans[key].text_sha256 for key in item["span_ids"]):
        raise FrameworkError("identity_conflict", "Frozen extraction module lost its original actual read set")
    for binding in item["artifact_bindings"]:
        original = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?",
                              (repo.run_id, binding["artifact_id"])).fetchone()
        if (original is None or digest(json.loads(original[0])) != binding["content_sha256"]
                or not set(binding["span_ids"]) <= reads.keys()):
            raise FrameworkError("identity_conflict", "Frozen extraction module object mapping changed")
    return item


def extraction_requirements(repo, db, target_id, *, modules=None, rereads=()):
    """Use the existing extraction frontier; blocked parsing needs new source work."""
    modules = extraction_modules(repo, db, target_id) if modules is None else modules
    documents = repo._target_documents(db, target_id)
    renewed = {span for item in rereads for span in item["span_ids"]}
    reviewer = reviewer_extraction_modules(repo, db, target_id)
    result = []
    for document in documents:
        declared = [item for item in modules if item["document_id"] == document.document_id]
        available = {span.span_id for span in document.spans}
        pending = [item["module_id"] for item in declared
            if item["status"] == "pending" and item["progressed"]
            or item["status"] in {"pending", "parsing_limited"}
            and bool((renewed & available) - set(item["span_ids"]))]
        for needed in reviewer:
            if needed["document_id"] != document.document_id:
                continue
            prior = next((item for item in declared if item["module_id"] == needed["module_id"]), None)
            committed = (db.execute("SELECT rowid FROM commits WHERE run_id=? AND task_id=?",
                (repo.run_id, prior["author_task_id"])).fetchone() if prior else None)
            # Author progress after this review can satisfy the extraction work,
            # but never resolves the independent review's scientific gap.
            addressed = committed and committed[0] > needed["review_commit_order"]
            if not addressed:
                pending.append(needed["module_id"])
        if not declared or pending:
            result.append({"source_id": document.source_id, "document_id": document.document_id,
                           "module_ids": sorted(set(pending))})
    return result


def reviewer_extraction_modules(repo, db, target_id):
    """Read exact omissions from formal assessments through their original gaps."""
    documents = {doc.document_id: doc for doc in repo._target_documents(db, target_id)}
    result = {}
    for gap in repo._gaps(db, target_id):
        if gap.status != "open":
            continue
        for review_id in gap.original_review_ids:
            row = db.execute("SELECT data FROM proposal_artifacts WHERE run_id=? AND artifact_id=? "
                "AND kind IN ('assessment','assessment_challenge')", (repo.run_id, review_id)).fetchone()
            if row is None:
                continue
            record = json.loads(row[0])
            body = record["data"]
            if record["target_id"] != target_id or not db.execute(
                    "SELECT 1 FROM proposal_heads WHERE run_id=? AND artifact_id=?",
                    (repo.run_id, body["candidate_id"])).fetchone():
                continue
            if repo.blobs.get(ScopedBlob.model_validate(record["content"])) != body:
                raise FrameworkError("identity_conflict", "Module omission lost its original independent assessment")
            commit = db.execute("SELECT c.rowid,t.data FROM commits c JOIN tasks t USING(run_id,task_id) "
                "WHERE c.run_id=? AND c.task_id=?", (repo.run_id, record["task_id"])).fetchone()
            if commit is None or json.loads(commit["data"])["role"] != "reviewer":
                raise FrameworkError("identity_conflict", "Module omission requires a committed independent Reviewer")
            for item in (body.get("material_coverage") or {}).get("module_coverage") or ():
                identity = "gap-coverage-" + digest([repo.run_id, body["candidate_id"],
                    "module:" + item["source_id"] + ":" + item["module_id"]])[:24]
                if item["judgment"] != "gap" or gap.gap_id != identity:
                    continue
                document = documents.get(item["document_id"])
                if document is None or document.source_id != item["source_id"]:
                    continue  # The old source objection remains historical, not a new-version read grant.
                refs = {span.span_id for span in document.spans}
                if not item["span_ids"] or not set(item["span_ids"]) <= refs:
                    raise FrameworkError("identity_conflict", "Module omission lost its exact original source citations")
                key = (item["source_id"], item["document_id"], item["module_id"])
                proof = {**item, "gap_id": gap.gap_id, "review_id": review_id,
                    "review_commit_order": commit[0], "assessment_content_sha256": digest(body)}
                if key not in result or result[key]["review_commit_order"] < commit[0]:
                    result[key] = proof
    return [result[key] for key in sorted(result)]


def extraction_mapping_diagnostics(repo, db, task, package, draft, reads):
    """Read-only source bindings shared by Agent feedback and final submission.

    A module mapping is an author's declaration. Report a bad declaration to
    that author without adding citations, removing mappings or changing claims.
    Authorization and stale-object errors remain hard failures.
    """
    if (task.work_kind != "extract" or package.scientific_coverage_contract != SCIENTIFIC_COVERAGE_CONTRACT
            or draft.extraction_coverage is None):
        return []
    actual = {read.span_id for read in reads}
    documents = {document.document_id: document for document in repo._documents(db, task)}
    authorized = {span.span_id for document in documents.values() for span in document.spans}
    requirements = {(item.source_id, item.document_id) for item in package.extraction_requirements or ()}
    objects = {kind: {} for kind in ("atom", "statement", "relation")}
    for kind, drafts in (("atom", draft.atoms), ("statement", draft.statements), ("relation", draft.relations)):
        for item in drafts:
            objects[kind].setdefault(item.key, item)  # Submission admits the first occurrence, never a later shadow.
    result = []
    mapped = {kind: set() for kind in objects}

    def object_spans(kind, item):
        if kind == "relation":
            if item.atom_key not in objects["atom"] or item.statement_key not in objects["statement"]:
                raise FrameworkError("unbound_source", "Relationship endpoints must identify submitted objects")
            return set(objects["atom"][item.atom_key].span_ids) | set(objects["statement"][item.statement_key].span_ids)
        return set(item.span_ids)

    def check(module, path, identity, cited):
        if not cited <= authorized:
            raise FrameworkError("scope_violation", "Mapped object cites a source outside this task's document grant")
        missing = cited - actual
        if missing:
            result.append({"code": "unread_source", "path": path, "object_id": identity,
                           "required_span_ids": sorted(missing)})
        if not cited.intersection(module.span_ids):
            result.append({"code": "module_mapping", "path": path, "object_id": identity,
                           "object_span_ids": sorted(cited), "module_span_ids": list(module.span_ids)})

    for index, module in enumerate(draft.extraction_coverage):
        document = documents.get(module.document_id)
        if ((module.source_id, module.document_id) not in requirements or document is None
                or document.source_id != module.source_id):
            raise FrameworkError("unbound_source", "Extraction module is outside its frozen source/document scope")
        if not set(module.span_ids) <= {span.span_id for span in document.spans}:
            raise FrameworkError("scope_violation", "Module cites a source span outside its exact authorized document")
        for kind, keys in (("atom", module.atom_keys), ("statement", module.statement_keys),
                           ("relation", module.relation_keys)):
            if len(keys) != len(set(keys)) or not set(keys) <= objects[kind].keys():
                raise FrameworkError("unbound_artifact", "Module mapping requires objects from this exact extraction draft")
            mapped[kind].update(keys)
            for position, key in enumerate(keys):
                item = objects[kind][key]
                cited = object_spans(kind, item)
                check(module, f"extraction_coverage.{index}.{kind}_keys.{position}", key, cited)
        if len(module.artifact_ids) != len(set(module.artifact_ids)) or not set(module.artifact_ids) <= set(package.artifact_ids):
            raise FrameworkError("unbound_artifact", "Reused module objects must belong to the task's frozen readable artifacts")
        for position, identity in enumerate(module.artifact_ids):
            artifact = repo._artifact(db, identity)
            if artifact["kind"] not in objects or not repo._artifact_current(db, artifact):
                raise FrameworkError("stale_dependency", "Reused module evidence must be a current scientific object")
            check(module, f"extraction_coverage.{index}.artifact_ids.{position}", identity,
                  repo._artifact_spans(db, identity))
    for kind, items in objects.items():
        for key in sorted(items.keys() - mapped[kind]):
            cited = object_spans(kind, items[key])
            if not cited <= authorized:
                raise FrameworkError("scope_violation", "Unmapped object cites a source outside this task's document grant")
            result.append({"code":"missing_module_mapping", "path":"extraction_coverage",
                           "object_kind":kind, "object_id":key, "mapping_field":kind + "_keys",
                           "object_span_ids":sorted(cited)})
            if cited - actual:
                result.append({"code":"unread_source", "path":"extraction_coverage",
                               "object_id":key, "required_span_ids":sorted(cited - actual)})
    return result


def extraction_module_structure(repo, db, task, package, draft, reads):
    """Existing module structure checks shared by submission and maintenance proof."""
    documents = {doc.document_id: doc for doc in repo._documents(db, task)}
    actual_reads = {read.span_id: read for read in reads}
    requirements = {(item.source_id, item.document_id): set(item.module_ids)
                    for item in package.extraction_requirements or ()}
    baseline = {(item['source_id'], item['document_id'], item['module_id']): item
                for item in (package.material_coverage or {}).get('extraction_modules', ())}
    declared = set()
    for module in draft.extraction_coverage or ():
        identity = (module.source_id, module.document_id, module.module_id)
        pair = identity[:2]
        document = documents.get(module.document_id)
        if (identity in declared or pair not in requirements or document is None
                or document.source_id != module.source_id):
            raise FrameworkError('unbound_source', 'Extraction module is duplicated or outside its frozen source/document scope')
        if identity in baseline and module.module_id not in requirements[pair]:
            raise FrameworkError('invalid_model_output', 'An already covered module is not assigned for extraction again')
        declared.add(identity)
        refs = {span.span_id: span for span in document.spans}
        if (len(module.span_ids) != len(set(module.span_ids)) or not set(module.span_ids) <= refs.keys()
                or not set(module.span_ids) <= actual_reads.keys()):
            raise FrameworkError('unread_source', 'Module citations require exact source spans actually read by this task')
        if any(actual_reads[key].text_sha256 != refs[key].text_sha256
                or actual_reads[key].document_id != module.document_id
                or (actual_reads[key].run_id, actual_reads[key].task_id) != (repo.run_id, task.task_id)
                for key in module.span_ids):
            raise FrameworkError('unbound_source', "Module source content differs from the task's actual readings")
        if not module.reason.strip():
            raise FrameworkError('invalid_model_output', 'Module dispositions require a concrete reason')
        if module.status == 'extracted':
            if not module.span_ids or not (module.atom_keys or module.statement_keys or module.relation_keys or module.artifact_ids):
                raise FrameworkError('invalid_model_output', 'Extracted modules require explicit source-bound scientific objects')
            if any(refs[key].uncertain for key in module.span_ids):
                raise FrameworkError('uncertain_source', 'An extracted module requires reliable citations; preserve parsing limits explicitly')
    if {identity[:2] for identity in declared} != requirements.keys() or any(
            not {(source, document, key) for key in expected} <= declared
            for (source, document), expected in requirements.items()):
        raise FrameworkError('invalid_model_output', 'Module receipt must preserve every assigned source and outstanding module')
    return documents, requirements, baseline


class ScienceSubmission:
    def _artifact(self, db, artifact_id):
        row = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?", (self.run_id, artifact_id)).fetchone()
        if not row:
            raise FrameworkError("unauthorized", "Artifact is outside this run")
        result = json.loads(row[0])
        reviews = [json.loads(r[0]) for r in db.execute("SELECT data FROM science_reviews WHERE run_id=? AND artifact_id=? ORDER BY rowid", (self.run_id, artifact_id))]
        result["review_status"] = reviews[-1]["verdict"] if reviews else "not_reviewed"
        result["review_ids"] = [r["review_id"] for r in reviews]
        return result

    def _target_artifacts(self, db, target_id):
        return [self._artifact(db, r[0]) for r in db.execute("SELECT artifact_id FROM artifact_targets WHERE run_id=? AND target_id=? ORDER BY rowid", (self.run_id, target_id))]

    def artifacts(self, task):
        with self.workspace.connection() as db:
            package = self._package(db, task)
            from .synthesis_feedback import require_current as require_synthesis_current
            require_synthesis_current(self, db, task, package)
            if "artifacts" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot inspect scientific artifacts")
            assigned = set(package.review_artifact_ids) if task.work_kind == "review" else set()
            result = []
            for key in package.artifact_ids:
                artifact = self._artifact(db, key)
                if key in assigned:
                    # A read-only review view, not a new artifact or a claim that
                    # the reviewer covered these sources. Use the same union as
                    # the submission gate, including both relation endpoints.
                    artifact = {**artifact, "required_source_span_ids": sorted(self._artifact_spans(db, key))}
                result.append(artifact)
            return result

    def _artifact_spans(self, db, artifact_id):
        artifact = self._artifact(db, artifact_id)
        if artifact["kind"] == "relation":
            return self._artifact_spans(db, artifact["data"]["atom_id"]) | self._artifact_spans(db, artifact["data"]["statement_id"])
        return set(artifact["data"].get("span_ids", ()))

    def _reads_current(self, db, reads):
        for read in reads:
            row = db.execute("SELECT d.source_id FROM documents d JOIN document_heads h ON d.run_id=h.run_id AND d.document_id=h.document_id WHERE d.run_id=? AND d.document_id=?", (self.run_id, read["document_id"])).fetchone()
            if row is None: return False
        return True

    def _artifact_current(self, db, artifact):
        from .scientific_continuation import invalidated_artifact
        if invalidated_artifact(self, db, artifact["artifact_id"]): return False
        if not self._reads_current(db, artifact.get("dependencies", ())): return False
        if artifact["kind"] in {"relation", "anchor", "gap_resolution"}:
            data = artifact["data"]
            question = self._question(db, data["target_id"])
            if data["question_revision"] != question["revision"]: return False
            if artifact["kind"] in {"anchor", "gap_resolution"} and data["evidence_revision"] != question["evidence_revision"]:
                return False
            if artifact["kind"] in {"anchor", "gap_resolution"} and set(data["document_scope_ids"]) != {d.document_id for d in self._target_documents(db, data["target_id"])}:
                return False
        return True

    def _artifact_usable(self, db, artifact):
        if artifact["review_status"] != "accepted" or not self._artifact_current(db, artifact):
            return False
        if artifact["kind"] == "relation":
            return all(self._artifact_usable(db, self._artifact(db, artifact["data"][key]))
                       for key in ("atom_id", "statement_id"))
        return True

    def _put_artifact(self, db, task, kind, data, reads):
        # Question-independent objects can be reused; relations include their question binding.
        semantic = {key: value for key, value in data.items() if key not in {"key", "atom_key", "statement_key"}}
        artifact_id = "artifact-" + digest([self.run_id, kind, semantic, [r.model_dump(mode="json") | {"task_id": ""} for r in reads]])[:24]
        body = {"artifact_id": artifact_id, "kind": kind, "data": data, "task_id": task.task_id,
                "dependencies": [r.model_dump(mode="json") for r in reads]}
        db.execute("INSERT OR IGNORE INTO science_artifacts VALUES (?,?,?,?,?)", (self.run_id, artifact_id, task.task_id, kind, dump(body)))
        db.execute("INSERT OR IGNORE INTO artifact_targets VALUES (?,?,?)", (self.run_id, artifact_id, task.target_id))
        db.execute("INSERT OR IGNORE INTO artifact_tasks VALUES (?,?,?)", (self.run_id, artifact_id, task.task_id))
        return artifact_id

    def _progress(self, db, target_id):
        docs = sorted(d.document_id for d in self._target_documents(db, target_id))
        artifacts = self._target_artifacts(db, target_id)
        # Source metadata, requests, summaries and query wording do not count as evidence progress.
        settings = json.loads(self._question(db, target_id)["data"])
        if settings.get("evidence_work_contract"):
            from .research_progress import _materials
            _, bindings, _ = _materials(db, self.run_id)
            qualified = sorted({(bindings[a["artifact_id"]], a["review_status"]) for a in artifacts
                if a["artifact_id"] in bindings and a["review_ids"] and self._artifact_current(db, a)})
            return digest([sorted((d.raw.sha256, d.text.sha256) for d in self._target_documents(db,target_id)),
                qualified, sorted((g.gap_id,g.status,g.resolution_id) for g in self._gaps(db,target_id) if g.status == "resolved")])
        if settings.get("material_coverage_required") is True:
            scientific = [(a["artifact_id"], a["review_status"]) for a in artifacts if a["kind"] != "source_screening"]
            choices = sorted({(a["data"]["source_id"], a["data"]["document_id"], a["data"]["judgment"])
                              for a in artifacts if a["kind"] == "source_screening"})
            gaps = [(g.gap_id, " ".join(g.needed_fact.casefold().split()), g.status, g.affected_ids)
                    for g in self._gaps(db, target_id)]
            return digest([docs, scientific, choices, gaps])
        return digest([docs, [(a["artifact_id"], a["review_status"]) for a in artifacts],
                       [g.model_dump(mode="json") for g in self._gaps(db, target_id)]])

    def _record_extraction_modules(self, db, task, package, draft, reads, content, submitted_ids):
        enabled = package.scientific_coverage_contract == SCIENTIFIC_COVERAGE_CONTRACT
        if not enabled:
            if draft.extraction_coverage is not None:
                raise FrameworkError("unauthorized", "Module coverage requires its frozen scientific-coverage contract")
            return []
        if draft.extraction_coverage is None or not draft.extraction_coverage:
            raise FrameworkError("invalid_model_output", "Extraction must declare relevant concrete modules and any unresolved coverage")
        mapping_defects = extraction_mapping_diagnostics(self, db, task, package, draft, reads)
        if mapping_defects:
            code = ("unread_source" if any(item["code"] == "unread_source" for item in mapping_defects)
                    else "unbound_artifact" if any(item["code"] == "missing_module_mapping" for item in mapping_defects)
                    else "invalid_model_output")
            raise FrameworkError(code, "Extraction module source mappings are invalid: " + dump(mapping_defects))
        documents, _, baseline = extraction_module_structure(self, db, task, package, draft, reads)
        items = []
        for module in draft.extraction_coverage:
            identity = (module.source_id, module.document_id, module.module_id)
            document = documents[module.document_id]
            previous = baseline.get(identity)
            refs = {span.span_id: span for span in document.spans}
            mapped = {kind: [] for kind in ("atom", "statement", "relation")}
            for kind, keys in (("atom", module.atom_keys), ("statement", module.statement_keys), ("relation", module.relation_keys)):
                if len(keys) != len(set(keys)) or not set(keys) <= submitted_ids[kind].keys():
                    raise FrameworkError("unbound_artifact", "Module mapping requires admitted objects from this exact extraction draft")
                mapped[kind].extend(submitted_ids[kind][key] for key in keys)
            if len(module.artifact_ids) != len(set(module.artifact_ids)) or not set(module.artifact_ids) <= set(package.artifact_ids):
                raise FrameworkError("unbound_artifact", "Reused module objects must belong to the task's frozen readable artifacts")
            for artifact_id in module.artifact_ids:
                artifact = self._artifact(db, artifact_id)
                if artifact["kind"] not in mapped or not self._artifact_current(db, artifact):
                    raise FrameworkError("stale_dependency", "Reused module evidence must be a current scientific object")
                mapped[artifact["kind"]].append(artifact_id)
            bindings = []
            for artifact_id in sorted({key for values in mapped.values() for key in values}):
                artifact = self._artifact(db, artifact_id)
                cited = self._artifact_spans(db, artifact_id)
                raw = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?", (self.run_id, artifact_id)).fetchone()[0]
                bindings.append({"artifact_id": artifact_id, "kind": artifact["kind"],
                                 "content_sha256": digest(json.loads(raw)), "span_ids": sorted(cited)})
            if module.status == "extracted" and (not bindings or not module.span_ids):
                raise FrameworkError("invalid_model_output", "Extracted modules require explicit source-bound scientific objects")
            document_fingerprint = digest(document.model_dump(mode="json"))
            progress = digest([document_fingerprint, module.module_id, module.status,
                               sorted(module.span_ids), bindings])
            item = {"source_id": module.source_id, "document_id": module.document_id,
                "module_id": module.module_id, "module_kind": module.module_kind,
                "status": module.status, "reason": module.reason, "span_ids": list(module.span_ids),
                **{kind + "_ids": sorted(set(values)) for kind, values in mapped.items()},
                "artifact_ids": [item["artifact_id"] for item in bindings],
                "artifact_bindings": bindings, "source_revision": document.source_revision,
                "raw_sha256": document.raw.sha256, "text_sha256": document.text.sha256,
                "parser_sha256": digest(document.parser.model_dump(mode="json")),
                "document_fingerprint": document_fingerprint,
                "source_references": [refs[key].model_dump(mode="json") for key in module.span_ids],
                "author_task_id": task.task_id, "receipt_id": task.task_id + ":result",
                "receipt_content": content.model_dump(mode="json"), "progress_fingerprint": progress,
                "progressed": previous is None or previous["progress_fingerprint"] != progress,
                "meaning": "Author-declared module coverage; not independent scientific acceptance."}
            item["coverage_sha256"] = digest(item)
            items.append(item)
        if not {identity for values in submitted_ids.values() for identity in values.values()} <= {
                identity for item in items for identity in item["artifact_ids"]}:
            raise FrameworkError("unbound_artifact", "Every newly extracted scientific object needs an explicit module mapping")
        self._check_task(db, task)
        db.execute("INSERT INTO metadata VALUES (?,?)", ("extraction-coverage:" + task.task_id, dump({
            "schema_version": SCIENTIFIC_COVERAGE_CONTRACT, "run_id": self.run_id,
            "task_id": task.task_id, "target_id": task.target_id, "modules": items})))
        return [ReceiptItem(key=f"module:{item['source_id']}:{item['module_id']}", status="recorded",
            detail=dump({"author_status": item["status"], "coverage_sha256": item["coverage_sha256"],
                         "independently_accepted": False})) for item in items]

    def submit(self, task, result):
        result = ScienceResult.model_validate(result)
        fingerprint = digest(result.model_dump(mode="json"))
        content = self.blobs.put(result.draft.model_dump(mode="json"))
        with self.workspace.transaction() as db:
            self._check_task(db, task)
            old = db.execute("SELECT fingerprint FROM science_commits WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise FrameworkError("identity_conflict", "Scientific submission identity changed")
                return self._receipt(db, task.task_id)
            package = self._package(db, task)
            from .extraction_scope import require_disjoint
            require_disjoint(self, db, task, package)
            if task.work_kind != "acquire":
                from .scientific_validation import require_search
                require_search(self, db, task.target_id)
            draft = result.draft
            from .synthesis_feedback import require_current as require_synthesis_current
            require_synthesis_current(self, db, task, package)
            if draft.kind != task.work_kind or (draft.kind == "review") != (task.role == "reviewer"):
                raise FrameworkError("unauthorized", "Author/reviewer or task-kind boundary violated")
            reads = self._science_reads(db, task.task_id)
            if result.read_set != reads:
                raise FrameworkError("unbound_source", "Submitted dependencies differ from the actual delivered spans")
            response_row = self._bind_response(db, task.task_id, result.call_ids, draft)
            from .worker_delivery import collect_worker_delivery, require_sources, require_package
            delivery = collect_worker_delivery(self, db, task, result.call_ids)
            require_sources(delivery, reads)
            require_package(delivery, task, package)
            if hasattr(self, "_validate_science_context"):
                self._validate_science_context(db, task, result.call_ids)
            cancelled = bool(db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0])
            read_ids = {r.span_id for r in reads}
            question = self._question(db, task.target_id)
            stale = question["revision"] != package.question_revision or not self._reads_current(db, [r.model_dump() for r in reads])
            if draft.kind in {"synthesize", "resolve_gap"}:
                stale |= question["evidence_revision"] != package.evidence_revision
                stale |= set(package.document_ids) != {d.document_id for d in self._target_documents(db, task.target_id)}
            reason = "Question, document or relevant evidence changed" if stale else None
            before = self._progress(db, task.target_id)
            item_results = []
            partial = False
            if not stale and not cancelled:
                if draft.source_screenings:
                    from .material_coverage import record_screenings
                    record_screenings(self, db, task, package, draft.source_screenings, reads)
                if draft.kind != "acquire" and not set(package.required_span_ids) <= read_ids:
                    raise FrameworkError("unread_source", "Required source context was not actually delivered")
                if draft.kind == "acquire":
                    from .evidence_work import record_outcome
                    record_outcome(self, db, task, package, draft, reads)
                if not set(draft.span_ids) <= read_ids:
                    raise FrameworkError("unread_source", "A draft cites an unread span")
                if draft.kind == "extract":
                    if not reads and (draft.atoms or draft.statements):
                        raise FrameworkError("unread_source", "Extraction requires original text")
                    atom_ids, statement_ids, relation_ids, submitted = {}, {}, {}, 0
                    for kind, drafts, ids in (("atom", draft.atoms, atom_ids), ("statement", draft.statements, statement_ids)):
                        for item in drafts:
                            if item.key in ids or not set(item.span_ids) <= read_ids:
                                item_results.append(ReceiptItem(key=item.key, status="rejected",
                                    code="unread_source", detail="Duplicate key or unread scientific citation"))
                                continue
                            relevant = tuple(r for r in reads if r.span_id in item.span_ids)
                            ids[item.key] = self._put_artifact(db, task, kind, item.model_dump(mode="json"), relevant)
                            submitted += 1
                            item_results.append(ReceiptItem(key=item.key, status="recorded"))
                    seen = set()
                    for relation in draft.relations:
                        if relation.key in seen or relation.atom_key not in atom_ids or relation.statement_key not in statement_ids:
                            item_results.append(ReceiptItem(key=relation.key, status="rejected",
                                code="unbound_source", detail="Relationship endpoints must identify submitted objects"))
                            continue
                        seen.add(relation.key)
                        data = relation.model_dump(mode="json") | {"atom_id": atom_ids[relation.atom_key], "statement_id": statement_ids[relation.statement_key],
                            "target_id": task.target_id, "question_revision": package.question_revision}
                        relation_ids[relation.key] = self._put_artifact(db, task, "relation", data, reads)
                        submitted += 1
                        item_results.append(ReceiptItem(key=relation.key, status="recorded"))
                    rejected = [item for item in item_results if item.status == "rejected"]
                    if rejected and not submitted:
                        raise FrameworkError(rejected[0].code, "Scientific submission was not committed: " +
                            dump([item.model_dump(mode="json") for item in rejected]))
                    partial = bool(rejected)
                    item_results.extend(self._record_extraction_modules(db, task, package, draft, reads, content,
                        {"atom": atom_ids, "statement": statement_ids, "relation": relation_ids}))
                    for doc_id in {r.document_id for r in reads}:
                        db.execute("INSERT OR IGNORE INTO extraction_documents VALUES (?,?,?,?)", (self.run_id, doc_id, task.task_id, task.target_id))
                elif draft.kind == "review":
                    from .review_diagnostics import diagnose
                    expected = set(package.review_artifact_ids)
                    # Diagnose first: unauthorized objects, undelivered required
                    # sources and unavailable original text stay whole-batch.
                    defects = diagnose(self, db, task, package, draft)
                    # A duplicated judgment is a defect of its position, not of the
                    # object: the first sound occurrence still commits.
                    blocked = {item.artifact_id: item.code for item in defects
                               if item.code in {"uncertain_source", "review_source_declaration"}
                               or (item.code == "review_coverage" and item.error_type == "not_assigned")}
                    already = {row[0] for row in db.execute(
                        "SELECT artifact_id FROM science_reviews WHERE run_id=? AND task_id=?", (self.run_id, task.task_id))}
                    declared, decided, adopted, gap_resolution_only = set(), set(already), 0, True
                    for item in draft.reviews:
                        identity = item.artifact_id
                        duplicate = identity in declared
                        declared.add(identity)
                        code = blocked.get(identity)
                        if duplicate and code is None:
                            code = "review_coverage"
                        if identity not in expected and code is None:
                            code = "review_coverage"
                        if identity in already and code is None:
                            item_results.append(ReceiptItem(key=identity, status="recorded", detail="Already recorded by this task"))
                            continue
                        if code is not None:
                            # One defective judgment no longer voids the sound ones.
                            item_results.append(ReceiptItem(key=identity, status="rejected", code=code,
                                detail="Assigned object keeps its own outstanding defect" if identity in expected
                                       else "Readable context, not a review target"))
                            continue
                        artifact = self._artifact(db, identity)
                        if db.execute("SELECT 1 FROM artifact_tasks WHERE run_id=? AND artifact_id=? AND task_id=?", (self.run_id, identity, task.task_id)).fetchone():
                            raise FrameworkError("unauthorized", "An author cannot review its own submission")
                        review = ReviewRecord(**item.model_dump(), review_id=task.task_id + ":review:" + identity,
                            run_id=self.run_id, task_id=task.task_id, read_set=reads)
                        db.execute("INSERT INTO science_reviews VALUES (?,?,?,?,?)", (self.run_id, review.review_id, identity, task.task_id, dump(review)))
                        if item.verdict != "accepted":
                            # A review fact and its actionable gap are committed
                            # together. Later supplementation receives the full
                            # original objection, not just a status or lookup ID.
                            gap_id = "gap-" + digest([self.run_id, task.target_id, identity,
                                                     item.verdict, item.reason])[:24]
                            old_gap = db.execute("SELECT data FROM science_gaps WHERE run_id=? AND gap_id=?", (self.run_id, gap_id)).fetchone()
                            prior_ids = EvidenceGap.model_validate_json(old_gap[0]).original_review_ids if old_gap else ()
                            gap = EvidenceGap(gap_id=gap_id, target_id=task.target_id,
                                description=item.reason,
                                needed_fact=f"Resolve the {item.verdict} review of this {artifact['kind']}: {item.reason}",
                                affected_ids=(identity,),
                                original_review_ids=tuple(dict.fromkeys((*prior_ids, review.review_id))))
                            db.execute("INSERT INTO science_gaps VALUES (?,?,?,?) ON CONFLICT(run_id,gap_id) DO UPDATE SET data=excluded.data",
                                       (self.run_id, gap_id, task.target_id, dump(gap)))
                        if artifact["kind"] != "gap_resolution":
                            gap_resolution_only = False
                        adopted += 1
                        decided.add(identity)
                        item_results.append(ReceiptItem(key=identity, status="recorded"))
                    outstanding = sorted(key for key in expected - declared if key not in already)
                    for key in outstanding:
                        item_results.append(ReceiptItem(key=key, status="rejected", code="review_coverage",
                            detail="No judgment was submitted for this assigned object"))
                    if expected and not adopted:
                        first = defects[0].code if defects else "review_coverage"
                        raise FrameworkError(first, "Source review was not committed: " +
                            dump([item.model_dump(mode="json") for item in defects]))
                    # Faithfulness reviews are immutable. A changed accepted evidence view invalidates syntheses.
                    if not gap_resolution_only:
                        db.execute("UPDATE questions SET evidence_revision=evidence_revision+1 WHERE run_id=? AND target_id=?", (self.run_id, task.target_id))
                    # Only an assigned object without a formal verdict leaves work
                    # outstanding; a duplicated or unassigned judgment is recorded
                    # on the receipt without voiding the committed verdicts.
                    partial = any(key not in decided for key in expected)
                elif draft.kind in {"synthesize", "resolve_gap"}:
                    if not draft.artifact_ids or not set(draft.artifact_ids) <= set(package.artifact_ids):
                        raise FrameworkError("unbound_source", "Synthesis requires explicitly authorized evidence")
                    if package.eligible_evidence_ids is not None and not set(draft.artifact_ids) <= set(package.eligible_evidence_ids):
                        raise FrameworkError("unreviewed_evidence", "Synthesis cannot adopt readable objections outside its frozen eligible_evidence_ids")
                    referenced = [self._artifact(db, key) for key in draft.artifact_ids]
                    if any(not self._artifact_usable(db, a) for a in referenced):
                        raise FrameworkError("unreviewed_evidence", "Synthesis requires current independently reviewed evidence")
                    # Mandatory objections and counterevidence remain in the full
                    # read dependencies; only the selected evidence is adopted.
                    adopted_spans = {span for key in draft.artifact_ids for span in self._artifact_spans(db, key)}
                    data = {"target_id": task.target_id, "question": package.question, "question_revision": package.question_revision,
                        "evidence_revision": package.evidence_revision, "text": draft.text, "conclusion": draft.conclusion,
                        "evidence_artifact_ids": list(draft.artifact_ids), "span_ids": sorted(adopted_spans), "document_scope_ids": list(package.document_ids)}
                    kind = "anchor"
                    if draft.kind == "resolve_gap":
                        kind = "gap_resolution"
                        data.update(gap_ids=[g.gap_id for g in package.gaps if g.status == "open"], resolved=draft.gap_resolved)
                    self._put_artifact(db, task, kind, data, reads)
            if hasattr(self, "_refresh_proposal_invalidations"):
                self._refresh_proposal_invalidations(db, task.task_id + ":result")
            after = self._progress(db, task.target_id)
            last = db.execute("SELECT progress FROM science_commits c JOIN tasks t ON c.run_id=t.run_id AND c.task_id=t.task_id WHERE c.run_id=? AND json_extract(t.data,'$.target_id')=? ORDER BY c.rowid DESC LIMIT 1", (self.run_id, task.target_id)).fetchone()
            # Acquisition may have durably added documents before this final submission.
            progressed = not stale and not cancelled and (before != after or (draft.kind == "acquire" and after != (last[0] if last else digest([[], [], [g.model_dump(mode="json") for g in self._gaps(db, task.target_id)]]))))
            db.execute("UPDATE questions SET no_progress=CASE WHEN ? THEN 0 ELSE no_progress+1 END WHERE run_id=? AND target_id=?", (int(progressed), self.run_id, task.target_id))
            if partial:
                # Sound items are already committed. The outstanding ones keep an
                # exact defect record so the existing correction lane can offer
                # only those objects again; nothing is silently dropped.
                rejected = [item for item in item_results if item.status == "rejected"]
                code = next((item.code for item in rejected if item.code), "review_coverage")
                db.execute("INSERT OR IGNORE INTO failures VALUES (?,?,?,?)", (self.run_id, task.task_id, code,
                    dump([item.model_dump(mode="json") for item in rejected])))
                self._event(db, task.task_id, "failed", task.task_id + ":" + code)
            receipt = Receipt(commit_id=task.task_id + ":result", run_id=self.run_id, task_id=task.task_id, target_id=task.target_id,
                status="rejected" if cancelled else "stale" if stale else "partial" if partial else "recorded",
                content=content, dependencies=(), items=tuple(item_results),
                reason="Task was cancelled before scientific submission" if cancelled else reason or ("Some items were not committed" if partial else None))
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task.task_id, task.target_id, fingerprint, dump(receipt)))
            db.execute("INSERT INTO science_commits VALUES (?,?,?,?)", (self.run_id, task.task_id, fingerprint, after))
            self._consume(db, task.task_id, result.call_ids, receipt.commit_id)
            self._event(db, task.task_id, receipt.status if stale or cancelled else "committed", receipt.commit_id)
            return receipt
