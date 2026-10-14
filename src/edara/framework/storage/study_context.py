"""Frozen execution authorizations and role-specific actual material delivery."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..domain.proposal import ArtifactRead, PROPOSAL_KINDS
from ..domain.study import STUDY_KINDS, STUDY_MODEL_KINDS, StudyTaskPackage
from .run_repository import dump
from .science_sources import digest


class StudyContext:
    def _study_goal(self, db, target_id):
        row = db.execute("SELECT data FROM study_goals WHERE run_id=? AND target_id=?", (self.run_id, target_id)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Study target is outside this run")
        return json.loads(row[0])

    def _assignment_capabilities(self, assignment):
        if assignment.work_kind == "execute_experiment":
            return ("execute_experiment", "subject", "status", "collect", "cancel")
        return super()._assignment_capabilities(assignment)

    def _package(self, db, task):
        if task.work_kind not in STUDY_KINDS: return super()._package(db, task)
        self._check_task(db, task)
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=? AND package_id=?",
                         (self.run_id, task.task_id, task.package_id)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Study task has no frozen package")
        return StudyTaskPackage.model_validate_json(row[0])

    def _analysis_identity(self, task, kind):
        family = f"{task.target_id}:{task.subject_id}:{kind}:{task.task_id}"
        return "proposal-" + digest([self.run_id, task.task_id, family, 1])[:24], family

    def _make_proposal_package(self, db, task, *, historical_ids=()):
        if task.work_kind not in STUDY_KINDS:
            if task.work_kind in {"revise_candidate", "check_candidate", "revise_proposal", "review_proposal"}:
                reviews = [a for a in self._head_records(db, task.target_id) if a["kind"] == "result_review"
                           and any(f["artifact_id"] in set(task.input_artifact_ids) | self._ancestor_versions(db, task.input_artifact_ids)
                                   for f in a["data"].get("findings", ()))]
                historical_ids = tuple(dict.fromkeys((*historical_ids, *(a["artifact_id"] for a in reviews))))
            return super()._make_proposal_package(db, task, historical_ids=historical_ids)
        goal = self._study_goal(db, task.target_id)
        count = db.execute("SELECT COUNT(*) FROM study_repairs WHERE run_id=? AND lineage_id=?", (self.run_id, task.goal_lineage_id)).fetchone()[0]
        if task.work_kind == "repair_implementation":
            if count >= 2: raise FrameworkError("repair_exhausted", "This experiment lineage used both technical repairs")
            db.execute("INSERT INTO study_repairs VALUES (?,?,?,?,?)", (self.run_id, task.goal_lineage_id, count + 1, task.task_id, dump({"status": "authorized"})))
            count += 1
        history = set(historical_ids)
        history.update(key for key in task.input_artifact_ids if not self._any_artifact(db, key)["current"])
        # Build the same source/condition package; only obligations differ.
        base = super()._make_proposal_package(db, task.model_copy(update={"work_kind": "method"}), historical_ids=tuple(history))
        revised = db.execute("SELECT 1 FROM proposal_revisions WHERE run_id=? AND lineage_id=? AND kind IN ('candidate','proposal')", (self.run_id, task.goal_lineage_id)).fetchone() is not None
        resources = goal["resources"]["validation" if revised else "initial"]
        requirements = dict(goal["execution_requirements"], data_resource_ids=[resources["input"]],
                            environment_id=goal.get("environment_id", "unprepared"))
        if revised:
            requirements["random_streams"] = requirements["validation_random_streams"]
        exposures = tuple(a[0] for a in db.execute("SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND kind='experiment_result' ORDER BY rowid", (self.run_id,)))
        derived = tuple(self._analysis_identity(task, kind)[0] for kind in ("analysis_result", "verification")) if task.work_kind in {"analyze", "reanalyze"} else ()
        obligations = ("Preserve the exact Method and Plan definitions and all validation obligations.",
                       "Separate execution, data validity, numerical verification and scientific interpretation.",
                       "Never disclose evaluator truth or another condition's private response to a Subject.")
        package = StudyTaskPackage.model_validate(base.model_dump(mode="json") | {
            "execution_requirements": requirements, "technical_repairs_used": count,
            "exposed_result_ids": exposures, "context_artifact_ids": derived,
            "stage_obligations": obligations, "obligations": obligations, "rules_version": "study-rules/v1",
            "result_informed_analysis": any(a["kind"] == "result_informed_analysis" for a in self._head_records(db, task.target_id))})
        if task.work_kind == "execute_experiment": self._freeze_commitment(db, task, package)
        return package

    def artifacts(self, task):
        if task.work_kind not in STUDY_KINDS: return super().artifacts(task)
        with self.workspace.transaction() as db:
            return [self._read_artifact(db, task, key) for key in self._package(db, task).artifact_ids]

    def _read_artifact(self, db, task, identity):
        if task.work_kind not in STUDY_KINDS: return super()._read_artifact(db, task, identity)
        package = self._package(db, task)
        if "read_artifact" not in task.allowed_capabilities or identity not in (*package.artifact_ids, *package.context_artifact_ids):
            raise FrameworkError("unauthorized", "Study artifact is outside this task's material grant")
        record = self._any_artifact(db, identity)
        reading = ArtifactRead(artifact_id=identity, content_hash=record["content_hash"], kind=record["kind"])
        db.execute("INSERT OR IGNORE INTO proposal_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, identity, dump(reading)))
        if record["kind"] == "experiment_result":
            db.execute("INSERT OR IGNORE INTO study_exposures VALUES (?,?,?)", (self.run_id, task.task_id, identity))
        return record

    def authorize_operation(self, task, kind, request, db=None):
        if task.work_kind not in STUDY_KINDS: return super().authorize_operation(task, kind, request, db)
        allowed = {"model", "summary"} if task.work_kind in STUDY_MODEL_KINDS else {"job", "subject"}
        if kind not in allowed: raise FrameworkError("unauthorized", "Work kind cannot use this call boundary")
        if db is None:
            with self.workspace.connection() as connection: return self.authorize_operation(task, kind, request, connection)
        package = self._package(db, task)
        if kind in {"job", "subject"}:
            commitment = self._commitment_for_task(db, task)
            if request.get("commitment_id") != commitment.commitment_id:
                raise FrameworkError("unbound_commitment", "Execution request differs from its frozen authorization")
            if kind == "subject": self._validate_subject_request(db, task, request)
        return package

    def check_dispatch_dependencies(self, db, task):
        if task.work_kind not in STUDY_KINDS: return super().check_dispatch_dependencies(db, task)
        package = self._package(db, task)
        if package.problem.model_dump(mode="json") != self._goal(db, task.target_id)["problem"]:
            raise FrameworkError("stale_dependency", "Research problem changed before dispatch")
        for key in task.input_artifact_ids:
            if key not in package.historical_artifact_ids and not self._any_artifact(db, key)["current"]:
                raise FrameworkError("stale_dependency", "Frozen study input changed before dispatch")
