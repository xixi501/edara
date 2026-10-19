"""Frozen task packages and actual prepared-request coverage for design work."""
from __future__ import annotations

import hashlib
import json
from ..domain.contracts import FrameworkError
from ..domain.proposal import ArtifactRead, PROPOSAL_KINDS, ProblemAnchor, ProposalTaskPackage, ReviewFinding
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .run_repository import dump


class ProposalContext:
    def _mandatory_proposal_ids(self, db, task, ids, historical, dependency_findings=()):
        """Only unrelated historical background may become an optional read.

        Keep every current object, input, objection and dependency. References
        inside scientific data also count, even without a dependency-table edge.
        """
        records = {key: self._any_artifact(db, key) for key in ids}
        required = set(ids) - set(historical)
        required.update(task.input_artifact_ids)
        required.update(f.artifact_id for f in dependency_findings)
        for key, record in records.items():
            data = record["data"]
            if (record.get("current") or data.get("findings") or data.get("obligations")
                    or data.get("relation") in {"contradicts", "bounds"}):
                required.add(key)

        def references(value):
            if isinstance(value, str):
                return {value} if value in records else set()
            if isinstance(value, dict):
                return set().union(*(references(child) for child in value.values()))
            if isinstance(value, (list, tuple)):
                return set().union(*(references(child) for child in value))
            return set()

        pending = list(required)
        while pending:
            identity = pending.pop()
            linked = references(records[identity]["data"])
            if self._is_proposal(db, identity):
                linked.update(row[0] for row in db.execute(
                    "SELECT dependency_id FROM proposal_dependencies WHERE run_id=? AND artifact_id=? AND kind='artifact'",
                    (self.run_id, identity)) if row[0] in records)
            for key in linked - required:
                required.add(key)
                pending.append(key)
        return tuple(sorted(required))

    def candidate_material_ids(self, task):
        """Read the exact usable source roles without recording new artifact reads."""
        if task.work_kind not in {"candidate", "revise_candidate"}:
            return None
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            package = self._package(db, task)
            atoms, evidence = [], []
            for identity in sorted(package.artifact_ids):
                record = self._any_artifact(db, identity)
                if record["kind"] not in {"atom", "statement", "relation"}:
                    continue
                if not record["current"] or not self._artifact_usable(db, record):
                    continue
                (atoms if record["kind"] == "atom" else evidence).append(identity)
        return {"atom_ids": tuple(atoms), "evidence_ids": tuple(evidence)}

    def _make_package(self, db, task, question):
        package = super()._make_package(db, task, question)
        if task.work_kind != "acquire": return package
        feedback = [a for a in self._head_records(db, task.target_id) if a["current"] and (
            a["kind"] in {"comparison", "comparison_challenge"} and a["data"]["recommendation"] == "supplement" or
            a["kind"] in {"assessment", "assessment_challenge", "proposal_review", "proposal_review_challenge"} and any(f.get("required_action") == "supplement" for f in a["data"]["findings"]))]
        if package.material_coverage:
            scoped_ids = {key for gap in package.gaps for key in (*gap.original_review_ids, *gap.affected_ids)}
            feedback.extend(a for a in self._head_records(db, task.target_id)
                            if a["artifact_id"] in scoped_ids and a not in feedback)
        if not feedback: return package
        references = set()
        for review in feedback:
            references.add(review["artifact_id"])
            if review.get("challenge_of"): references.add(review["challenge_of"])
            for key in ("candidate_id", "method_id", "plan_id"):
                if review["data"].get(key): references.add(review["data"][key])
            for key in ("candidate_ids", "assessment_ids"):
                references.update(review["data"].get(key, ()))
        settings = json.loads(question["data"])
        queries = tuple(settings.get("supplement_query_terms", package.query_terms))
        return package.model_copy(update={"context_artifact_ids": tuple(sorted(references)), "query_terms": queries})

    def context_artifacts(self, task):
        with self.workspace.transaction() as db:
            package = self._package(db, task)
            if "artifacts" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot read contextual proposal feedback")
            result = []
            for identity in package.context_artifact_ids:
                record = self._any_artifact(db, identity)
                reading = ArtifactRead(artifact_id=identity, content_hash=record["content_hash"], kind=record["kind"])
                db.execute("INSERT OR IGNORE INTO proposal_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, identity, dump(reading)))
                result.append(record)
            return result

    def _validate_science_context(self, db, task, call_ids):
        package = self._package(db, task)
        if package.context_artifact_ids:
            reads = self._proposal_reads(db, task.task_id)
            if {r.artifact_id for r in reads} != set(package.context_artifact_ids):
                raise FrameworkError("unread_artifact", "Supplementation lacks its original comparison and scientific findings")
            self._prepared_artifact_coverage(db, task, call_ids, reads)

    def _package(self, db, task):
        if task.work_kind not in PROPOSAL_KINDS:
            return super()._package(db, task)
        self._check_task(db, task)
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=? AND package_id=?",
                         (self.run_id, task.task_id, task.package_id)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Proposal task has no frozen package")
        package = ProposalTaskPackage.model_validate_json(row[0])
        from ..design.rules import rubric_context
        if package.rubrics != rubric_context(task.work_kind):
            raise FrameworkError("rubric_binding", "Task package changed its complete frozen Rubrics")
        from .contribution_review import required as coverage_required
        from ..domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
        expected = SCIENTIFIC_COVERAGE_CONTRACT if coverage_required(self, db, task.target_id) else None
        if package.scientific_coverage_contract != expected:
            raise FrameworkError("unbound_package", "Scientific coverage contract differs from the frozen question")
        if task.correction_of:
            from .review_corrections import require_binding
            require_binding(self, db, task, package)
        elif task.challenge_of:
            from .review_pairs import challenge_package
            if package != challenge_package(self, db, task):
                raise FrameworkError("review_conflict", "Blind challenge package differs from the original scientific snapshot")
        return package

    def _make_proposal_package(self, db, task, *, historical_ids=()):
        from .review_pairs import REVIEW_KINDS, challenge, challenge_package, obligations, finding_projection
        if task.challenge_of:
            return challenge_package(self, db, task, check_current=True)
        from ..design.rules import stage_obligations, rubric_context
        goal = self._goal(db, task.target_id)
        question = self._question(db, task.target_id)
        settings = json.loads(question["data"])
        inputs = [self._any_artifact(db, key) for key in task.input_artifact_ids]
        atoms = ({u["atom_id"] for a in inputs if a["kind"] == "candidate"
                  for u in a["data"]["material_uses"]} if task.work_kind != "revise_candidate" else set())
        view = self._evidence_view(db, task.target_id, atoms)
        ids = set(task.input_artifact_ids) | set(historical_ids) | set(view.artifact_ids) | set(view.pending_ids) | set(view.counterevidence_ids)
        for record in inputs:
            if record.get("challenge_of"):
                ids.add(record["challenge_of"])
            if record["kind"] in REVIEW_KINDS.values():
                second = challenge(self, db, record)
                if second:
                    ids.add(second["artifact_id"])
        from .material_coverage import material_state, review_checklist
        coverage = material_state(self, db, task.target_id)
        if coverage is not None:
            # Independent design coverage may need baselines not adopted by the
            # author. Expose the authorized reviewed evidence, not only its uses.
            ids.update(a["artifact_id"] for a in self._target_artifacts(db, task.target_id)
                       if a["kind"] in {"atom", "statement", "relation"} and self._artifact_usable(db, a))
        # Include original feedback and its affected versions as explicit history.
        historical = set(historical_ids)
        dependency_findings = []
        if task.work_kind == "revise_candidate":
            stale_candidates = [a for a in inputs if a["kind"] == "candidate" and not a["current"]]
            if stale_candidates:
                historical.update(a["artifact_id"] for a in inputs if not a["current"])
                for candidate in stale_candidates:
                    for cause in db.execute("SELECT cause_id,reason FROM proposal_invalidations WHERE run_id=? AND artifact_id=?", (self.run_id, candidate["artifact_id"])):
                        dependency_findings.append(ReviewFinding(key="dependency-" + digest([candidate["artifact_id"], cause[0]])[:16],
                            artifact_id=candidate["artifact_id"], locations=("material_uses", "mechanism", "scope"),
                            reason="Kernel dependency fact (not a scientific verdict): " + cause[1],
                            required_change="Re-read the current source versions and revise the affected use or claim; independent scientific reassessment is required."))
                pending = list(historical)
                while pending:
                    key = pending.pop()
                    if not self._is_proposal(db, key): continue
                    for row in db.execute("SELECT dependency_id FROM proposal_dependencies WHERE run_id=? AND artifact_id=? AND kind='artifact'", (self.run_id, key)):
                        if row[0] not in historical:
                            historical.add(row[0]); pending.append(row[0])
                # A current source is still eligible evidence even when also
                # encountered through an earlier comparison's history.
                historical.difference_update(view.artifact_ids)
        for key in tuple(historical):
            record = self._any_artifact(db, key)
            for finding in record["data"].get("findings", ()):
                affected = finding["artifact_id"]
                self._any_artifact(db, affected)  # Run ownership is checked here.
                if affected not in task.input_artifact_ids:
                    historical.add(affected)
        ids.update(historical)
        memory_context = self.runtime_settings().get("memory_contract") == "edara.research-memory/v1"
        mandatory = (self._mandatory_proposal_ids(db, task, ids, historical, dependency_findings)
                     if memory_context else tuple(sorted(ids)))
        spans = set()
        for key in mandatory:
            record = self._any_artifact(db, key)
            if not self._is_proposal(db, key):
                spans.update(self._artifact_spans(db, key))
            else:
                spans.update(r["span_id"] for r in record.get("source_reads", ()))
        documents = self._target_documents(db, task.target_id)
        # Historical source versions stay available for feedback; they are not
        # silently substituted by a newer parse of the same source.
        document_ids = {d.document_id for d in documents}
        for key in ids:
            record = self._any_artifact(db, key)
            document_ids.update(r["document_id"] for r in record.get("source_reads", record.get("dependencies", ())))
        source_ids = {r[0] for doc in document_ids for r in db.execute(
            "SELECT source_id FROM documents WHERE run_id=? AND document_id=?", (self.run_id, doc))}
        subject = next((s for s in goal["subjects"] if s["subject_id"] == task.subject_id), None)
        brief = subject["brief"] if subject else "Develop and independently review the selected exact research design."
        review_findings, finding_sources = finding_projection([self._any_artifact(db, key) for key in ids])
        from .evidence_work import outcomes
        from .contribution_review import enabled as coverage_enabled, evidence_sources
        strict = coverage_enabled(settings)
        checklist = review_checklist(inputs, [key for key in ids if not self._is_proposal(db, key)
            and self._artifact_usable(db, self._artifact(db, key))], task.work_kind) if coverage is not None or task.role == "reviewer" else {}
        if strict:
            from ..design.rules import required_claim_locations
            from .scientific_coverage import candidate_scope
            checklist["scientific_coverage"] = {
                "contract": settings["scientific_coverage_contract"],
                "candidate_scopes": {item["artifact_id"]: candidate_scope(item, coverage["scientific_exploration"])
                                     for item in inputs if item["kind"] == "candidate"},
                "claim_locations": {item["artifact_id"]: sorted(required_claim_locations(item))
                                    for item in inputs if item["kind"] == "candidate"},
                "source_dependencies": {key: sorted(evidence_sources(self, db, self._artifact(db, key)))
                                        for key in ids if not self._is_proposal(db, key)},
                "instructions": (
                    "Use all original rubrics stage-relatively. Assess each located claim as existing fact, supported inference or "
                    "untested hypothesis, preserving conditions, experimental scope, limitations and shared-source dependence. "
                    "Multiple atoms from one paper are not independent replications; bounds are not experimental counterevidence. "
                    "Compare nearest work, the specific difference and knowledge increment. Both a new method and an independently "
                    "informative mechanism study can qualify; renaming, more components or repeating a known ablation cannot qualify alone. "
                    "Review relevant modules and exclusions, not atom counts. Check existing methods, experiments and competing baselines "
                    "before deferring new experiments. A completed empty search proves only the query outcome, not absence of prior work. "
                    "When evidence is insufficient, preserve a located finding, coverage gap or testable validation obligation; "
                    "do not turn topic classification or source-faithfulness acceptance into candidate approval.")}
        return ProposalTaskPackage(package_id=task.package_id, run_id=self.run_id, task_id=task.task_id,
            target_id=task.target_id, subject_id=task.subject_id, goal_lineage_id=goal["lineage_id"],
            question=settings["question"], question_revision=question["revision"], evidence_revision=question["evidence_revision"],
            obligations=stage_obligations(task.work_kind), stage_obligations=stage_obligations(task.work_kind),
            rubrics=rubric_context(task.work_kind),
            conditions=tuple(settings.get("conditions", ())),
            counterevidence=tuple(self._any_artifact(db, k)["data"].get("reason", "") for k in view.counterevidence_ids),
            gaps=self._gaps(db, task.target_id), material_coverage=coverage, source_ids=tuple(sorted(source_ids)), document_ids=tuple(sorted(document_ids)),
            acquisition_outcomes=tuple(outcomes(self, db, task.target_id)),
            required_span_ids=tuple(sorted(spans)), artifact_ids=tuple(sorted(ids)),
            context_contract="edara.research-memory/v1" if memory_context else None,
            scientific_coverage_contract=settings.get("scientific_coverage_contract"),
            mandatory_artifact_ids=mandatory if memory_context else None,
            review_artifact_ids=task.input_artifact_ids if task.role == "reviewer" else (),
            allowed_providers=(), query_terms=(),
            input_token_limit=settings.get("role_limits", {}).get(task.role, {}).get("input_token_limit", settings.get("proposal_input_limit", 256000)),
            output_token_limit=settings.get("role_limits", {}).get(task.role, {}).get("output_token_limit", settings.get("proposal_output_limit", 16000)),
            problem=ProblemAnchor.model_validate(goal["problem"]), evidence_view=view,
            design_brief=brief, finding_ids=tuple(dict.fromkeys((*(f.key for f in review_findings), *(f.key for f in dependency_findings)))),
            historical_artifact_ids=tuple(sorted(historical)), dependency_findings=tuple(dependency_findings),
            review_obligations=obligations([self._any_artifact(db, key) for key in ids]),
            review_findings=review_findings, finding_sources=finding_sources,
            review_checklist=checklist)

    def _live_source_reads(self, db, package, records, reads):
        historical, live = set(), set()
        for identity, record in records.items():
            spans = {r["span_id"] for r in record.get("source_reads", record.get("dependencies", ()))}
            if not self._is_proposal(db, identity): spans.update(self._artifact_spans(db, identity))
            (historical if identity in package.historical_artifact_ids else live).update(spans)
        return tuple(r for r in reads if r.span_id not in historical - live)

    def _prepared_artifact_coverage(self, db, task, call_ids, reads):
        found, spans, packages = set(), set(), []
        package = self._package(db, task)

        def scan(value):
            if isinstance(value, dict):
                if value.get("kind") == "task_package":
                    from ..context.builder import restore_dependencies
                    value = restore_dependencies(value)
                if value.get("artifact_id") and value.get("content_hash") and "data" in value:
                    identity = value["artifact_id"]
                    if identity in set(package.artifact_ids) | set(package.context_artifact_ids):
                        original = self._any_artifact(db, identity)
                        if (digest(value["data"]) == original["content_hash"] == value["content_hash"]
                                and value.get("bound_materials", []) == original.get("bound_materials", [])):
                            found.add((identity, value["content_hash"]))
                if value.get("kind") == "task_package" and "package" in value:
                    packages.append(value["package"])
                if isinstance(value.get("ref"), dict) and isinstance(value.get("text"), str):
                    ref = value["ref"]
                    actual_hash = hashlib.sha256(value["text"].encode()).hexdigest()
                    if ref.get("text_sha256") == actual_hash:
                        spans.add((ref.get("span_id"), actual_hash))
                for child in value.values(): scan(child)
            elif isinstance(value, (list, tuple)):
                for child in value: scan(child)
            elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
                try: child = json.loads(value)
                except ValueError: return
                if not isinstance(child, str): scan(child)

        for call_id in call_ids:
            row = self._operation(db, call_id, task.task_id)
            scan(self.blobs.get(ScopedBlob.model_validate_json(row["request_ref"])))
        missing = {(r.artifact_id, r.content_hash) for r in reads} - found
        if missing:
            raise FrameworkError("artifact_delivery", "A claimed artifact read was never delivered in an actual prepared model request")
        from ..context.builder import context_package
        expected_package = context_package(task, package).model_dump(mode="json")
        if not packages or any(p != expected_package for p in packages):
            raise FrameworkError("unbound_package", "Prepared proposal requests must contain their complete frozen task package")
        if {(r.span_id, r.text_sha256) for r in self._science_reads(db, task.task_id)} - spans:
            raise FrameworkError("source_delivery", "Actual proposal requests lack the immutable source text in the claimed read set")

    def authorize_operation(self, task, kind, request, db=None):
        if task.work_kind not in PROPOSAL_KINDS:
            return super().authorize_operation(task, kind, request, db)
        if kind not in {"model", "summary"}:
            raise FrameworkError("unauthorized", "Design tasks cannot expand their source or experiment permissions")
        if db is None:
            with self.workspace.connection() as connection:
                self._package(connection, task)
        else:
            self._package(db, task)

    def check_dispatch_dependencies(self, db, task):
        if task.work_kind not in PROPOSAL_KINDS:
            return super().check_dispatch_dependencies(db, task)
        from .research_progress import require_current_execution
        require_current_execution(self, db)
        package = self._package(db, task)
        if task.correction_of:
            from .review_corrections import current
            if not current(self, db, task, package.review_submission_feedback):
                raise FrameworkError("stale_dependency", "Review correction lost its original scientific snapshot")
        if task.challenge_of and not self._any_artifact(db, task.challenge_of)["current"]:
            raise FrameworkError("stale_dependency", "The initial review changed before its blind challenge")
        if package.problem.model_dump(mode="json") != self._goal(db, task.target_id)["problem"]:
            raise FrameworkError("stale_dependency", "Problem semantics changed before sending")
        for identity in task.input_artifact_ids:
            if identity not in package.historical_artifact_ids and not self._any_artifact(db, identity)["current"]:
                raise FrameworkError("stale_dependency", "A task input version is no longer current")
