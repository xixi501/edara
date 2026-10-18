"""One transaction validates dependencies, submits scientific content and consumes responses."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..domain.science import ScienceResult, ReviewRecord, DocumentRevision, EvidenceGap
from ..domain.workspace import Receipt, ReceiptItem
from .science_sources import digest
from .run_repository import dump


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
            draft = result.draft
            from .synthesis_feedback import require_current as require_synthesis_current
            require_synthesis_current(self, db, task, package)
            if draft.kind != task.work_kind or (draft.kind == "review") != (task.role == "reviewer"):
                raise FrameworkError("unauthorized", "Author/reviewer or task-kind boundary violated")
            reads = self._science_reads(db, task.task_id)
            if result.read_set != reads:
                raise FrameworkError("unbound_source", "Submitted dependencies differ from the actual delivered spans")
            response_row = self._bind_response(db, task.task_id, result.call_ids, draft)
            if draft.kind == "review" and self.workspace.identity["mode"] == "live":
                from .review_diagnostics import require_request_sources
                require_request_sources(self, package, response_row)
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
                    atom_ids, statement_ids, submitted = {}, {}, 0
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
                        self._put_artifact(db, task, "relation", data, reads)
                        submitted += 1
                        item_results.append(ReceiptItem(key=relation.key, status="recorded"))
                    rejected = [item for item in item_results if item.status == "rejected"]
                    if rejected and not submitted:
                        raise FrameworkError(rejected[0].code, "Scientific submission was not committed: " +
                            dump([item.model_dump(mode="json") for item in rejected]))
                    partial = bool(rejected)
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
