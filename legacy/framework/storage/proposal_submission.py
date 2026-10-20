"""Atomic scientific submission, revision, response consumption and notification."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..domain.proposal import PROPOSAL_KINDS, ProposalResult, ProposalManifest, ValidationObligation
from ..domain.workspace import Receipt
from ..domain.science import EvidenceGap
from .run_repository import dump
from .science_sources import digest


class ProposalSubmission:
    def submit(self, task, result):
        if task.work_kind not in PROPOSAL_KINDS:
            return super().submit(task, result)
        from ..design import rules
        result = ProposalResult.model_validate(result)
        fingerprint = digest(result.model_dump(mode="json"))
        content = self.blobs.put(result.draft.model_dump(mode="json"))
        with self.workspace.transaction() as db:
            self._check_task(db, task)
            old = db.execute("SELECT fingerprint FROM proposal_commits WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
            if old:
                if old[0] != fingerprint: raise FrameworkError("identity_conflict", "Proposal submission identity changed")
                return self._receipt(db, task.task_id)
            package = self._package(db, task)
            if task.work_kind != "external_evaluation":
                from .scientific_validation import require_search
                require_search(self, db, task.target_id)
            from .contribution_review import required as coverage_required
            scientific_coverage = coverage_required(self, db, task.target_id)
            draft = result.draft
            reviewer = draft.kind in {"check_candidate", "compare_candidates", "review_proposal"}
            if draft.kind != task.work_kind or reviewer != (task.role == "reviewer"):
                raise FrameworkError("unauthorized", "Proposal author and independent review responsibilities differ")
            from .review_corrections import enabled
            if reviewer and enabled(self, db, task.target_id):
                rules.require_actionable_review(draft)
            reads = self._science_reads(db, task.task_id)
            artifact_reads = self._proposal_reads(db, task.task_id)
            if result.read_set != reads or result.artifact_read_set != artifact_reads:
                raise FrameworkError("unbound_source", "Proposal dependencies differ from actual delivered material")
            self._bind_response(db, task.task_id, result.call_ids, draft)
            cancelled = bool(db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0])
            self._prepared_artifact_coverage(db, task, result.call_ids, artifact_reads)
            actual_ids = {r.artifact_id for r in artifact_reads}
            from ..context.builder import mandatory_artifact_ids
            if not set(mandatory_artifact_ids(package)) <= actual_ids or not set(package.required_span_ids) <= {r.span_id for r in reads}:
                raise FrameworkError("unread_artifact", "Mandatory proposal or source input was not actually delivered")
            records = {key: self._any_artifact(db, key) for key in actual_ids}
            if reviewer and enabled(self, db, task.target_id):
                review = draft.assessment or draft.comparison or draft.review
                rules.validate_finding_locations(review.findings, records)
            if draft.revision and not set(draft.revision.new_evidence_ids) <= actual_ids:
                raise FrameworkError("unread_artifact", "Revision cites new evidence outside its actual read set")
            inputs = [records[key] for key in task.input_artifact_ids]
            history = set(package.historical_artifact_ids)
            live_reads = self._live_source_reads(db, package, records, reads)
            stale = package.problem.model_dump(mode="json") != self._goal(db, task.target_id)["problem"]
            stale |= not self._reads_current(db, [r.model_dump(mode="json") for r in live_reads])
            stale |= any(not a["current"] for key, a in records.items() if key not in history)
            atoms = ({u["atom_id"] for a in inputs if a["kind"] == "candidate" for u in a["data"]["material_uses"]}
                     if task.work_kind != "revise_candidate" else set())
            stale |= self._evidence_view(db, task.target_id, atoms).fingerprint != package.evidence_view.fingerprint
            stale |= bool(task.challenge_of and not self._any_artifact(db, task.challenge_of)["current"])
            if reviewer and any(a["task_id"] == task.task_id for a in inputs):
                raise FrameworkError("unauthorized", "An author cannot review its own proposal version")
            created = []
            if not stale and not cancelled:
                live_dependencies = tuple(key for key in actual_ids if key not in history)

                def require(identity, kind):
                    record = records.get(identity)
                    if record is None or record["kind"] != kind:
                        raise FrameworkError("unbound_artifact", f"Expected actually read {kind} version")
                    return record

                def put(kind, payload, dependencies=live_dependencies, **kwargs):
                    if task.challenge_of:
                        primary = self._any_artifact(db, task.challenge_of)
                        from .review_pairs import binding
                        kwargs.update(family_id=primary["family_id"] + ":challenge:" + primary["artifact_id"],
                                      challenge_of=primary["artifact_id"], challenge_binding=binding(self, db, primary))
                        kind += "_challenge"
                        dependencies = (*dependencies, primary["artifact_id"])
                    identity = self._put_proposal(db, task, kind, payload,
                        dependencies=dependencies, reads=live_reads, **kwargs)
                    created.append(identity)
                    return identity

                if draft.kind in {"candidate", "revise_candidate"}:
                    candidate = draft.candidate
                    bound = rules.bind_materials(candidate, list(records.values()))
                    for use in candidate.material_uses:
                        for key in (use.atom_id, *use.evidence_ids):
                            source = records.get(key)
                            if source is None or not self._artifact_usable(db, source):
                                raise FrameworkError("unreviewed_evidence", "Candidate claims require current independently reviewed source evidence")
                    dependencies = tuple(dict.fromkeys(k for use in candidate.material_uses for k in (use.atom_id, *use.evidence_ids)))
                    family = None
                    if draft.kind == "revise_candidate":
                        originals = [a for a in inputs if a["kind"] == "candidate"]
                        if len(originals) != 1: raise FrameworkError("revision_scope", "Revision must target one exact candidate")
                        original = originals[0]
                        if set(draft.revision.original_ids) != {original["artifact_id"]}:
                            raise FrameworkError("revision_scope", "Revision cannot replace the other candidate")
                        findings = self._revision_findings(inputs, {original["artifact_id"]}, package.review_findings)
                        findings.extend(f.model_dump(mode="json") for f in package.dependency_findings)
                        rules.validate_revision(original["data"], candidate.model_dump(mode="json"), draft.revision, findings, root_kind="candidate")
                        family = original["family_id"]
                    identity = put("candidate", candidate.model_dump(mode="json"), dependencies=dependencies,
                                   bound_materials=[m.model_dump(mode="json") if hasattr(m, "model_dump") else m for m in bound], family_id=family)
                    if draft.revision: self._record_revision(db, task, draft.revision, created, findings)
                elif draft.kind == "check_candidate":
                    candidate = require(draft.assessment.candidate_id, "candidate")
                    rules.validate_assessment(candidate, draft.assessment, strict=scientific_coverage)
                    if scientific_coverage:
                        from .contribution_review import validate_evidence
                        validate_evidence(self, db, draft.assessment, records)
                    from .material_coverage import validate_coverage
                    validate_coverage(self, db, task, package, draft.assessment, records, reads)
                    if any(not set(item.evidence_ids) <= actual_ids for item in (*draft.assessment.conditions, *draft.assessment.interactions)):
                        raise FrameworkError("unread_artifact", "Scientific assessment cites evidence outside its actual read set")
                    if tuple(a["artifact_id"] for a in inputs if a["kind"] == "candidate") != (candidate["artifact_id"],):
                        raise FrameworkError("review_scope", "Candidate review must match its assigned candidate")
                    self._validate_findings(draft.assessment.findings, actual_ids)
                    self._check_resolution_coverage(draft.assessment, records, history, package)
                    assessment_id = put("assessment", draft.assessment.model_dump(mode="json"), projection_atoms=tuple(atoms))
                    self._record_resolution(db, task, draft.assessment, assessment_id)
                    if enabled(self, db, task.target_id):
                        self._record_evidence_gaps(db, task, assessment_id,
                            [f for f in draft.assessment.findings if f.blocking and f.required_action == "supplement"])
                    if package.material_coverage:
                        from .material_coverage import record_gaps
                        record_gaps(self, db, task, assessment_id, draft.assessment)
                elif draft.kind == "compare_candidates":
                    candidates = [require(key, "candidate") for key in draft.comparison.candidate_ids]
                    assessments = [require(key, "assessment") for key in draft.comparison.assessment_ids]
                    from .review_pairs import require_ready
                    for assessment in assessments:
                        require_ready(self, db, assessment)
                    if set(task.input_artifact_ids) != {a["artifact_id"] for a in candidates + assessments}:
                        raise FrameworkError("comparison_scope", "Comparison must cover exactly both frozen candidates and assessments")
                    rules.validate_comparison(draft.comparison, candidates, assessments, strict=scientific_coverage)
                    if scientific_coverage:
                        from .contribution_review import require_assessment
                        for assessment in assessments:
                            require_assessment(self, db, assessment)
                    if draft.comparison.recommendation == "select":
                        require_ready(self, db, next(a for a in assessments if a["data"]["candidate_id"] ==
                                      draft.comparison.preferred_candidate_id), approval=True)
                    if package.material_coverage and draft.comparison.recommendation == "select":
                        from .material_coverage import selectable
                        chosen = draft.comparison.preferred_candidate_id
                        if not any(a["data"]["candidate_id"] == chosen and selectable(a["data"]) for a in assessments):
                            raise FrameworkError("material_coverage", "Selection recommendation retains a material evidence gap")
                    self._validate_findings(draft.comparison.findings, actual_ids)
                    comparison_id = put("comparison", draft.comparison.model_dump(mode="json"), projection_atoms=tuple(atoms))
                    if draft.comparison.recommendation == "supplement":
                        if not draft.comparison.findings:
                            raise FrameworkError("missing_evidence_gap", "Supplementation must identify the original concrete scientific gap")
                        self._record_evidence_gaps(db, task, comparison_id, draft.comparison.findings)
                elif draft.kind in {"method", "plan", "revise_proposal"}:
                    selected = next((a for a in inputs if a["kind"] == "selection"), None)
                    if selected is None:
                        raise FrameworkError("unselected_candidate", "Only a selected exact candidate may enter Method or Plan")
                    chosen = selected["data"]["candidate_id"]
                    candidate = require(chosen, "candidate")
                    assessment = next(a for a in inputs if a["kind"] == "assessment" and a["data"]["candidate_id"] == chosen)
                    from .review_pairs import require_ready, require_selection
                    require_ready(self, db, assessment, approval=True)
                    require_selection(self, db, self._any_artifact(db, selected["data"]["comparison_id"]), chosen)
                    obligations = package.review_obligations
                    if draft.kind == "method":
                        rules.validate_method(candidate, draft.method)
                        put("method", draft.method.model_dump(mode="json"))
                    elif draft.kind == "plan":
                        method = require(draft.plan.method_id, "method")
                        rules.validate_plan(method, draft.plan, obligations)
                        put("plan", draft.plan.model_dump(mode="json"))
                    else:
                        old_method = next(a for a in inputs if a["kind"] == "method")
                        old_plan = next(a for a in inputs if a["kind"] == "plan")
                        review = next(a for a in inputs if a["kind"] in {"proposal_review", "proposal_review_challenge", "result_review"})
                        if set(draft.revision.original_ids) != {old_method["artifact_id"], old_plan["artifact_id"]}:
                            raise FrameworkError("revision_scope", "Linked repair requires the exact Method and Plan")
                        findings = self._revision_findings([review], {old_method["artifact_id"], old_plan["artifact_id"]}, package.review_findings)
                        for finding in findings:
                            prefix = "method." if finding["artifact_id"] == old_method["artifact_id"] else "plan."
                            finding["locations"] = [p if p.startswith(("method.", "plan.")) else prefix + p for p in finding["locations"]]
                        rules.validate_revision({"method": old_method["data"], "plan": old_plan["data"]},
                            {"method": draft.method.model_dump(mode="json"), "plan": draft.plan.model_dump(mode="json")},
                            draft.revision, findings)
                        if any(f["locations"] and any(p.startswith("candidate") for p in f["locations"]) for f in review["data"]["findings"] if f["blocking"]):
                            raise FrameworkError("candidate_revision_required", "A mechanism or claim repair must return to the candidate quota")
                        rules.validate_method(candidate, draft.method)
                        if draft.plan.method_id != old_method["artifact_id"]:
                            raise FrameworkError("unbound_artifact", "Linked repair references its authorized original Method; storage assigns the replacement")
                        # Feedback is preserved as history, not a dependency that
                        # makes a replacement immediately depend on its obsolete parent.
                        excluded = {old_method["artifact_id"], old_plan["artifact_id"], review["artifact_id"]}
                        if review.get("challenge_of"):
                            excluded.add(review["challenge_of"])
                        deps = tuple(k for k in live_dependencies if k not in excluded)
                        method_id = old_method["artifact_id"]
                        if draft.method.model_dump(mode="json") != old_method["data"]:
                            method_id = put("method", draft.method.model_dump(mode="json"), dependencies=deps, family_id=old_method["family_id"])
                        method = self._any_artifact(db, method_id)
                        plan = draft.plan.model_copy(update={"method_id": method_id})
                        rules.validate_plan(method, plan, obligations)
                        if plan.model_dump(mode="json") != old_plan["data"]:
                            put("plan", plan.model_dump(mode="json"), dependencies=(*deps, method_id), family_id=old_plan["family_id"])
                        self._record_revision(db, task, draft.revision, created, self._revision_findings([review],
                            {old_method["artifact_id"], old_plan["artifact_id"]}, package.review_findings))
                elif draft.kind == "review_proposal":
                    for key, kind in ((draft.review.candidate_id, "candidate"), (draft.review.method_id, "method"), (draft.review.plan_id, "plan")):
                        require(key, kind)
                        if key not in task.input_artifact_ids: raise FrameworkError("review_scope", "Final review is not bound to its exact authorized proposal")
                    rules.validate_review(draft.review, actual_ids, strict=scientific_coverage,
                        candidate=records[draft.review.candidate_id],
                        obligations=records[draft.review.plan_id]["data"]["obligations"])
                    self._validate_findings(draft.review.findings, actual_ids)
                    self._check_resolution_coverage(draft.review, records, history, package)
                    review_id = put("proposal_review", draft.review.model_dump(mode="json"))
                    self._record_resolution(db, task, draft.review, review_id)
                    self._record_evidence_gaps(db, task, review_id,
                        [f for f in draft.review.findings if f.required_action == "supplement"])
                self._refresh_proposal_invalidations(db, task.task_id + ":result")
                if draft.kind in {"method", "plan", "revise_proposal", "review_proposal"}:
                    self._save_manifest(db, task, task.target_id)
            goal = self._goal(db, task.target_id)
            goal["no_progress"] = 0 if created else goal.get("no_progress", 0) + 1
            db.execute("UPDATE proposal_goals SET data=? WHERE run_id=? AND target_id=?", (dump(goal), self.run_id, task.target_id))
            receipt = Receipt(commit_id=task.task_id + ":result", run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, status="rejected" if cancelled else "stale" if stale else "recorded", content=content, dependencies=(),
                reason="Task was cancelled before scientific submission" if cancelled else "Relevant proposal input or evidence changed" if stale else None)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task.task_id, task.target_id, fingerprint, dump(receipt)))
            db.execute("INSERT INTO proposal_commits VALUES (?,?,?)", (self.run_id, task.task_id, fingerprint))
            self._consume(db, task.task_id, result.call_ids, receipt.commit_id)
            self._event(db, task.task_id, "rejected" if cancelled else "stale" if stale else "committed", receipt.commit_id)
            return receipt

    @staticmethod
    def _validate_findings(findings, allowed):
        if len({f.key for f in findings}) != len(findings) or any(f.artifact_id not in allowed for f in findings):
            raise FrameworkError("review_scope", "Findings must uniquely identify actually read affected versions")

    @staticmethod
    def _revision_findings(records, originals, projected=None):
        if projected is not None:
            return [f.model_dump(mode="json") for f in projected if f.artifact_id in originals]
        findings = {}
        for record in records:
            for finding in record["data"].get("findings", ()):
                if finding["artifact_id"] not in originals: continue
                if finding["key"] in findings and findings[finding["key"]] != finding:
                    raise FrameworkError("finding_conflict", "An original finding key has conflicting scientific content")
                findings[finding["key"]] = dict(finding)
        return list(findings.values())

    @staticmethod
    def _check_resolution_coverage(review, records, history, package=None):
        if package is not None:
            originals = [f.model_dump(mode="json") for f in package.review_findings
                         if set(package.finding_sources[f.key]["review_ids"]) & set(history)]
        else:
            originals = [f for key in history for f in records[key]["data"].get("findings", ())]
        known = {f["key"] for f in originals if f["blocking"]}
        covered = set(review.resolved_finding_keys) | {f.key for f in review.findings}
        if not known <= covered or not set(review.resolved_finding_keys) <= known:
            raise FrameworkError("review_coverage", "Rereview must resolve or retain every original blocking finding")
        if set(review.resolved_finding_keys) & {f.key for f in review.findings if f.blocking}:
            raise FrameworkError("review_resolution_conflict", "A finding cannot be both resolved and blocking")
        if review.resolved_finding_keys and not review.resolution_evidence:
            raise FrameworkError("unreviewed_resolution", "Resolved findings require independent resolution reasons")

    def _record_resolution(self, db, task, review, review_id):
        if review.resolved_finding_keys:
            self._put_proposal(db, task, "resolution", {"review_id": review_id,
                "resolved_finding_keys": list(review.resolved_finding_keys),
                "resolution_evidence": list(review.resolution_evidence)}, dependencies=(review_id,))

    def _record_revision(self, db, task, revision, created, findings):
        from .research_progress import record
        data = revision.model_dump(mode="json") | {"new_ids": list(created), "resolution_status": "awaiting_independent_review",
            "findings": findings}
        record(self, db, task, data)
        self._put_proposal(db, task, "revision", data, dependencies=())

    def _record_evidence_gaps(self, db, task, review_id, findings):
        for finding in findings:
            gap = EvidenceGap(gap_id=review_id + ":gap:" + finding.key, target_id=task.target_id,
                description=finding.reason, needed_fact=finding.required_change,
                affected_ids=(finding.artifact_id,), original_review_ids=(review_id,))
            db.execute("INSERT INTO science_gaps VALUES (?,?,?,?)", (self.run_id, gap.gap_id, task.target_id, dump(gap)))

    def _save_manifest(self, db, task, target_id):
        records = [a for a in self._head_records(db, target_id) if a["current"]]
        selection = next((a for a in reversed(records) if a["kind"] == "selection"), None)
        if selection is None: return None
        chosen = selection["data"]["candidate_id"]
        method = next((a for a in reversed(records) if a["kind"] == "method" and a["data"]["candidate_id"] == chosen), None)
        plan = next((a for a in reversed(records) if a["kind"] == "plan" and method and a["data"]["method_id"] == method["artifact_id"]), None)
        review = next((a for a in reversed(records) if a["kind"] == "proposal_review" and plan and a["data"]["plan_id"] == plan["artifact_id"] and a["data"]["method_id"] == method["artifact_id"]), None)
        from .review_pairs import pair, ready, challenge
        reviews = pair(self, db, review) if review else ()
        second = challenge(self, db, review) if review else None
        scientific_ready = True
        from .contribution_review import required as coverage_required
        if coverage_required(self, db, target_id):
            from .review_pairs import require_selection
            from .contribution_review import validate_final
            try:
                require_selection(self, db, self._any_artifact(db, selection["data"]["comparison_id"]), chosen)
                for item in reviews:
                    validate_final(self, db, item)
            except FrameworkError:
                scientific_ready = False
        findings = tuple(dict.fromkeys(f["key"] for r in reviews for f in r["data"]["findings"] if f["blocking"]))
        obligations = plan["data"]["obligations"] if plan else next((a["data"]["obligations"] for a in records if a["kind"] == "assessment" and a["data"]["candidate_id"] == chosen), [])
        manifest = ProposalManifest(status="review_incomplete" if not scientific_ready or review is None or not ready(self, db, review) else "open_issues" if findings else "accepted",
            anchor_id=self._goal(db, target_id)["anchor_id"], candidate_id=chosen,
            comparison_id=selection["data"]["comparison_id"], selection_id=selection["artifact_id"],
            method_id=method["artifact_id"] if method else None, plan_id=plan["artifact_id"] if plan else None,
            review_id=review["artifact_id"] if review else None, challenge_id=second["artifact_id"] if second else None,
            open_findings=findings,
            open_gap_ids=tuple(g.gap_id for g in self._gaps(db, target_id) if g.status == "open"),
            validation_obligations=tuple(ValidationObligation.model_validate(o) for o in obligations))
        payload = manifest.model_dump(mode="json")
        if any(a["kind"] == "manifest" and a["data"] == payload for a in records): return payload
        scoped = task.model_copy(update={"target_id": target_id, "subject_id": target_id + ":proposal"})
        dependencies = tuple(x for x in (selection["artifact_id"], method["artifact_id"] if method else None,
            plan["artifact_id"] if plan else None, review["artifact_id"] if review else None,
            second["artifact_id"] if second else None) if x)
        self._put_proposal(db, scoped, "manifest", payload, dependencies=dependencies)
        return payload
