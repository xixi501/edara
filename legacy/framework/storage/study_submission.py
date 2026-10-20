"""One transaction binds scientific drafts, real dependencies and response consumption."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..domain.study import STUDY_MODEL_KINDS, StudyResult
from ..domain.workspace import Receipt
from .run_repository import dump
from .science_sources import digest

IMPLEMENTATION_COVERAGE = frozenset({"method", "plan", "groups", "information_boundary", "analysis_unit",
                                    "metrics", "resources", "validation_obligations"})


class StudySubmission:
    def submit(self, task, result):
        if task.work_kind not in STUDY_MODEL_KINDS: return super().submit(task, result)
        result = StudyResult.model_validate(result)
        fingerprint = digest(result.model_dump(mode="json"))
        content = self.blobs.put(result.draft.model_dump(mode="json"))
        with self.workspace.transaction() as db:
            self._check_task(db, task)
            old = db.execute("SELECT fingerprint FROM proposal_commits WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
            if old:
                if old[0] != fingerprint: raise FrameworkError("identity_conflict", "Study submission changed under its stable identity")
                return self._receipt(db, task.task_id)
            draft, package = result.draft, self._package(db, task)
            if draft.kind != task.work_kind or (draft.kind in {"review_implementation", "review_result"}) != (task.role == "reviewer"):
                raise FrameworkError("unauthorized", "Authors cannot provide independent approval")
            reads, artifact_reads = self._science_reads(db, task.task_id), self._proposal_reads(db, task.task_id)
            if result.read_set != reads or result.artifact_read_set != artifact_reads:
                raise FrameworkError("unbound_source", "Submitted dependencies differ from tool-recorded actual reads")
            self._bind_response(db, task.task_id, result.call_ids, draft)
            self._prepared_artifact_coverage(db, task, result.call_ids, artifact_reads)
            actual_ids = {r.artifact_id for r in artifact_reads}
            if not set((*package.artifact_ids, *package.context_artifact_ids)) <= actual_ids:
                raise FrameworkError("unread_artifact", "Mandatory study definitions were not delivered to the model")
            if not set(package.required_span_ids) <= {r.span_id for r in reads}:
                raise FrameworkError("unread_source", "Mandatory source context was omitted")
            records = {key: self._any_artifact(db, key) for key in actual_ids}
            history = set(package.historical_artifact_ids)
            live_reads = self._live_source_reads(db, package, records, reads)
            stale = (package.problem.model_dump(mode="json") != self._goal(db, task.target_id)["problem"] or
                     not self._reads_current(db, [r.model_dump(mode="json") for r in live_reads]) or
                     any(not a["current"] for key, a in records.items() if key not in history))
            cancelled = bool(db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0])
            created = []

            def require(identity, kind):
                record = records.get(identity)
                if record is None or record["kind"] != kind:
                    raise FrameworkError("unbound_artifact", f"Expected actually read {kind} version")
                return record

            def put(kind, data, *, facts=False, dependencies=None):
                deps = tuple(key for key in actual_ids if key not in history) if dependencies is None else tuple(dependencies)
                identity = self._put_proposal(db, task, kind, data, dependencies=() if facts else deps,
                    reads=() if facts else live_reads,
                    family_id=f"{task.target_id}:{task.subject_id}:{kind}:{task.task_id}" if facts else None)
                if facts: self._bind_historical(db, identity, deps)
                created.append(identity)
                return identity

            if not stale and not cancelled:
                if draft.kind == "specify_experiment":
                    spec, analysis = draft.spec, draft.analysis_spec
                    method, plan = require(spec.method_id, "method"), require(spec.plan_id, "plan")
                    if plan["data"]["method_id"] != method["artifact_id"]:
                        raise FrameworkError("spec_scope", "Executable specification binds inconsistent Method and Plan versions")
                    requirements = package.execution_requirements
                    if tuple(spec.data_resource_ids) != tuple(requirements["data_resource_ids"]):
                        raise FrameworkError("unauthorized", "Only the allocated input partition can enter execution")
                    if spec.backend != requirements["backend"] or set(spec.groups) != {analysis.baseline_group, analysis.candidate_group}:
                        raise FrameworkError("spec_scope", "Backend and paired analysis groups must match the grant")
                    if analysis.metric != requirements["metric"] or spec.repetitions != requirements["repetitions"]:
                        raise FrameworkError("definition_gap", "Metric or replication definition differs from the approved task requirements")
                    for field in ("random_streams", "groups", "limits", "data_allocation", "stopping_rules"):
                        actual = spec.model_dump(mode="json")[field]
                        if field not in requirements or actual != requirements[field]:
                            raise FrameworkError("definition_gap", f"Executable {field} differs from the explicit frozen task requirement")
                    for field in ("value_unit", "confidence", "meaningful_effect", "minimum_units", "aggregation", "missing_rule", "exclusion_rules", "interval_method", "interpretation_rules"):
                        if field not in requirements or analysis.model_dump(mode="json")[field] != requirements[field]:
                            raise FrameworkError("definition_gap", f"Analysis {field} is missing or changed from its approved definition")
                    for field in ("estimand", "direction", "baseline_group", "candidate_group", "pairing_keys", "independent_unit"):
                        key = "analysis_independent_unit" if field == "independent_unit" else field
                        if key not in requirements or analysis.model_dump(mode="json")[field] != requirements[key]:
                            raise FrameworkError("definition_gap", f"Analysis {field} is missing or changed from its approved scientific contrast")
                    if spec.purpose != "study":
                        raise FrameworkError("definition_gap", "A smoke test or pilot cannot satisfy a study task")
                    # Unsupported calculations are explicit before collection.
                    from ..analysis.rules import check_supported
                    check_supported(analysis)
                    put("experiment_spec", spec.model_dump(mode="json"))
                    put("analysis_spec", analysis.model_dump(mode="json"))
                elif draft.kind in {"implement", "repair_implementation"}:
                    implementation = draft.implementation
                    require(implementation.method_id, "method"); require(implementation.plan_id, "plan")
                    if draft.kind == "repair_implementation":
                        original = require(draft.repair.original_implementation_id, "implementation")
                        quota = db.execute("SELECT number FROM study_repairs WHERE run_id=? AND lineage_id=? AND task_id=?", (self.run_id, task.goal_lineage_id, task.task_id)).fetchone()
                        if quota is None: raise FrameworkError("repair_exhausted", "Task does not own a technical repair allowance")
                        if (implementation.method_id, implementation.plan_id, implementation.input_contract, implementation.output_contract) != (
                            original["data"]["method_id"], original["data"]["plan_id"], original["data"]["input_contract"], original["data"]["output_contract"]):
                            raise FrameworkError("scientific_revision_required", "Technical repair cannot change the frozen scientific definition or I/O contract")
                        findings = self._revision_findings(list(records.values()), {original["artifact_id"]})
                        if not draft.repair.finding_ids or not set(draft.repair.finding_ids) <= {f["key"] for f in findings}:
                            raise FrameworkError("repair_binding", "Technical repair must address an original concrete implementation finding")
                        if implementation.model_dump(mode="json") == original["data"]:
                            raise FrameworkError("ineffective_repair", "Unchanged code is not a technical repair")
                        db.execute("UPDATE study_repairs SET record=? WHERE run_id=? AND task_id=?", (dump(draft.repair), self.run_id, task.task_id))
                    deps = tuple(key for key, record in records.items() if key not in history and record["kind"] not in {"implementation", "implementation_review", "experiment_result", "result_review"})
                    put("implementation", implementation.model_dump(mode="json"), dependencies=deps)
                elif draft.kind == "review_implementation":
                    review = draft.implementation_review
                    for key, kind in ((review.spec_id, "experiment_spec"), (review.analysis_spec_id, "analysis_spec"), (review.implementation_id, "implementation")):
                        record = require(key, kind)
                        if record["task_id"] == task.task_id: raise FrameworkError("unauthorized", "Implementation cannot self-approve")
                    self._validate_findings(review.findings, actual_ids)
                    if not IMPLEMENTATION_COVERAGE <= set(review.coverage):
                        raise FrameworkError("review_coverage", "Implementation review omits required scientific or execution checks")
                    if review.verdict == "accepted" and any(f.blocking for f in review.findings):
                        raise FrameworkError("review_conflict", "Blocking implementation findings cannot be approved")
                    put("implementation_review", review.model_dump(mode="json"))
                elif draft.kind in {"analyze", "reanalyze"}:
                    interpretation = draft.interpretation
                    require(interpretation.result_id, "experiment_result")
                    analysis = require(interpretation.analysis_id, "analysis_result")
                    require(interpretation.verification_id, "verification")
                    self._check_calculation_binding(db, interpretation.result_id, interpretation.analysis_id, interpretation.verification_id)
                    if draft.kind == "reanalyze":
                        original = next(a for a in records.values() if a["kind"] == "analysis_spec")
                        # New definitions are preserved as exploratory; no old
                        # frozen analysis or original raw observation is replaced.
                        from ..analysis.rules import check_supported
                        check_supported(draft.analysis_spec)
                        new_spec_id = put("analysis_spec", draft.analysis_spec.model_dump(mode="json"), facts=True)
                        put("result_informed_analysis", {"spec_id": new_spec_id, "spec": draft.analysis_spec.model_dump(mode="json"), "result_id": interpretation.result_id,
                            "original_spec_id": original["artifact_id"], "exposed_result_ids": list(package.exposed_result_ids),
                            "confirmation": "requires_new_commitment_and_unseen_validation_data"}, facts=True)
                    if analysis["data"]["scientific_observation"] == "not_assessable" and not interpretation.limitations:
                        raise FrameworkError("analysis_scope", "Invalid or unsupported results require explicit limitations")
                    else:
                        binding = self._analysis_spec_binding(db, interpretation.analysis_id)
                        if binding not in actual_ids: raise FrameworkError("unbound_analysis", "Interpretation has not read the analysis definition actually calculated")
                        put("analysis_interpretation", interpretation.model_dump(mode="json") | {"analysis_spec_id": binding}, facts=True)
                elif draft.kind == "review_result":
                    review = draft.result_review
                    output = require(review.result_id, "experiment_result")
                    analysis = require(review.analysis_id, "analysis_result")["data"]
                    verification = require(review.verification_id, "verification")["data"]
                    self._check_calculation_binding(db, review.result_id, review.analysis_id, review.verification_id)
                    self._validate_findings(review.findings, actual_ids)
                    valid = (output["data"]["execution_status"] == "succeeded" and not output["data"].get("input_stale")
                             and analysis["data_status"] == "valid" and verification["status"] == "verified")
                    if review.scientific_observation != (analysis["scientific_observation"] if valid else "not_assessable"):
                        raise FrameworkError("review_conflict", "Execution failure or unverified data cannot become a scientific observation")
                    if review.verdict == "accepted" and not valid:
                        raise FrameworkError("review_incomplete", "Scientific acceptance requires valid data and independent numerical verification")
                    identity = put("result_review", review.model_dump(mode="json"), facts=True)
                    if review.verdict == "accepted": self._record_experimental_evidence(db, task, identity, review, output)
                self._refresh_proposal_invalidations(db, task.task_id + ":result")
            goal = self._goal(db, task.target_id)
            goal["no_progress"] = 0 if created else goal.get("no_progress", 0) + 1
            db.execute("UPDATE proposal_goals SET data=? WHERE run_id=? AND target_id=?", (dump(goal), self.run_id, task.target_id))
            receipt = Receipt(commit_id=task.task_id + ":result", run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, status="rejected" if cancelled else "stale" if stale else "recorded", content=content,
                dependencies=(), reason="Cancelled before submission" if cancelled else "Relevant frozen input changed" if stale else None)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task.task_id, task.target_id, fingerprint, dump(receipt)))
            db.execute("INSERT INTO proposal_commits VALUES (?,?,?)", (self.run_id, task.task_id, fingerprint))
            self._consume(db, task.task_id, result.call_ids, receipt.commit_id)
            self._event(db, task.task_id, "rejected" if cancelled else "stale" if stale else "committed", receipt.commit_id)
            self._save_manifest(db, task, task.target_id)
            return receipt

    def _bind_historical(self, db, identity, references):
        for key in references:
            record = self._any_artifact(db, key)
            db.execute("INSERT INTO proposal_dependencies VALUES (?,?,?,?,?)", (self.run_id, identity, key, "historical_binding", record["content_hash"]))

    def _record_experimental_evidence(self, db, task, review_id, review, output):
        commitment = self._commitment(db, output["data"]["commitment_id"])
        body = {"review_id": review_id, "result_id": output["artifact_id"], "candidate_id": commitment.candidate_id,
                "scientific_observation": review.scientific_observation, "source_kind": "experiment", "findings": [f.model_dump(mode="json") for f in review.findings]}
        evidence_id = self._put_proposal(db, task, "experimental_evidence", body, dependencies=(review_id,))
        # Invalidate applications of the affected exact candidate, not every
        # candidate using the same paper or the same research-question version.
        if review.scientific_observation == "negative" and review.findings:
            for row in db.execute("SELECT artifact_id,data FROM proposal_artifacts WHERE run_id=? AND kind='assessment'", (self.run_id,)):
                if json.loads(row[1])["data"]["candidate_id"] == commitment.candidate_id:
                    self._invalidate(db, row[0], evidence_id, "Independently reviewed experimental counterevidence affects this candidate application")
