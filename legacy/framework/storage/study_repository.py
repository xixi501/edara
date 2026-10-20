"""Study authorization extends the same Policy/Kernel and immutable proposal store."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..domain.workspace import Assignment
from ..domain.study import STUDY_KINDS, StudyManifest
from .proposal_repository import ProposalRepository, create_proposal_run
from .study_context import StudyContext
from .study_submission import StudySubmission
from .study_execution import StudyExecution
from .run_repository import dump
from .science_sources import digest


class StudyRepository(StudyContext, StudySubmission, StudyExecution, ProposalRepository):
    study = True

    def configure_subject_endpoint(self, endpoint):
        from ..providers.subject import SubjectTransport
        SubjectTransport(endpoint)
        with self.workspace.transaction() as db:
            if db.execute("SELECT 1 FROM operations WHERE run_id=?", (self.run_id,)).fetchone():
                raise FrameworkError("immutable_configuration", "Subject endpoint must be frozen before the first model request")
            for row in db.execute("SELECT target_id,data FROM study_goals WHERE run_id=?", (self.run_id,)).fetchall():
                data = json.loads(row[1])
                if data["execution_requirements"]["backend"] != "http_fixture":
                    raise FrameworkError("unauthorized", "CPU study does not authorize a Subject service")
                data["execution_requirements"]["subject_endpoint"] = endpoint
                db.execute("UPDATE study_goals SET data=? WHERE run_id=? AND target_id=?", (dump(data), self.run_id, row[0]))

    def _view(self, db, row):
        view = super()._view(db, row)
        goal = self._study_goal(db, row["target_id"])
        view["study"] = {"execution_requirements": goal["execution_requirements"],
            "technical_repairs_used": db.execute("SELECT COUNT(*) FROM study_repairs WHERE run_id=? AND lineage_id=?", (self.run_id, goal["lineage_id"])).fetchone()[0],
            "environment_ready": goal.get("environment_id") is not None,
            "artifacts": [a for a in view["proposal"]["artifacts"] if a["kind"] in STUDY_ARTIFACTS],
            "qualified_experimental_evidence": [a for a in view["proposal"]["artifacts"] if a["kind"] == "experimental_evidence" and a["current"]]}
        view["study"]["commitments"] = [{"commitment_id": r["commitment_id"],
            "subject_id": self._task(db, r["task_id"]).subject_id,
            "input_ids": list(self._task(db, r["task_id"]).input_artifact_ids)}
            for r in db.execute("SELECT commitment_id,task_id FROM study_commitments WHERE run_id=? ORDER BY rowid", (self.run_id,))]
        return view

    def legal_actions(self, observation):
        if observation.paused or observation.stopped: return []
        base = super().legal_actions(observation)
        result = [a for a in base if a["action"] in {"wait", "cancel"}]
        busy = {(t.subject_id, t.work_kind) for t in observation.tasks if t.task_id in observation.pending_task_ids}
        failed = {(t.subject_id, t.work_kind) for t in observation.tasks if t.task_id in observation.blocked_task_ids}

        def offer(target, subject, kind, inputs):
            if (subject, kind) in busy | failed: return
            from .research_progress import revision_allowed
            if kind in {"revise_candidate", "revise_proposal"} and not revision_allowed(p, kind, inputs): return
            role = "reviewer" if kind in {"review_implementation", "review_result"} else "experiment"
            if kind in {"revise_candidate", "revise_proposal"}: role = "design"
            item = Assignment(target_id=target, subject_id=subject, role=role, work_kind=kind, input_ids=tuple(dict.fromkeys(inputs)))
            result.append({"action": "dispatch", "assignments": [item.model_dump(mode="json")]})

        for view in observation.research:
            target, p = view["target_id"], view["proposal"]
            if p["no_progress"] >= 2 and p.get("revision_progress") is None: continue
            records = p["artifacts"]
            current = [a for a in records if a["current"]]
            by_id = {a["artifact_id"]: a for a in records}
            # Result feedback is bound to an original exact version. It remains
            # visible after revision; unchanged work cannot be authorized again.
            feedback = [a for a in current if a["kind"] == "result_review" and a["data"]["recommended_action"] in {"revise_candidate", "revise_proposal"}]
            active_feedback = next((a for a in reversed(feedback) if any(
                by_id.get(f["artifact_id"], {}).get("current") and f["blocking"] for f in a["data"]["findings"])), None)
            if active_feedback:
                action = active_feedback["data"]["recommended_action"]
                affected = [by_id[f["artifact_id"]] for f in active_feedback["data"]["findings"] if f["artifact_id"] in by_id]
                if action == "revise_candidate":
                    candidate = next((a for a in affected if a["kind"] == "candidate"), None)
                    if candidate: offer(target, candidate["subject_id"], action, (candidate["artifact_id"], active_feedback["artifact_id"]))
                elif action == "revise_proposal":
                    selection = p["selection"]
                    if selection:
                        ids = [a["artifact_id"] for a in current if a["kind"] in {"candidate", "assessment", "method", "plan", "selection"}
                               and (a["kind"] == "selection" or a["data"].get("candidate_id", a["artifact_id"]) == selection["data"]["candidate_id"])]
                        offer(target, target + ":proposal", action, (*ids, active_feedback["artifact_id"]))
                continue
            # Experimental counterevidence can invalidate a design's current
            # application while its frozen definition remains the authority for
            # retrospective analysis. Reanalysis never re-enters execution.
            posthoc_pending = False
            for frozen in reversed(view["study"]["commitments"]):
                output = next((a for a in records if a["kind"] == "experiment_result" and a["data"]["commitment_id"] == frozen["commitment_id"]), None)
                if output is None: continue
                reviews = [a for a in records if a["kind"] == "result_review" and a["data"]["result_id"] == output["artifact_id"]]
                request_review = next((a for a in reversed(reviews) if a["data"]["recommended_action"] == "reanalyze"), None)
                if request_review is None: continue
                exploratory = next((a for a in reversed(records) if a["kind"] == "result_informed_analysis" and a["data"].get("result_id") == output["artifact_id"]), None)
                original_ids = tuple(frozen["input_ids"])
                if not all(key in by_id for key in original_ids): continue
                if exploratory is None:
                    offer(target, frozen["subject_id"], "reanalyze", (*original_ids, output["artifact_id"], request_review["artifact_id"],
                          request_review["data"]["analysis_id"], request_review["data"]["verification_id"]))
                    posthoc_pending = True; break
                new_spec = exploratory["data"]["spec_id"]
                ids = tuple(key for key in original_ids if by_id[key]["kind"] != "analysis_spec") + (new_spec, exploratory["artifact_id"], output["artifact_id"])
                interpreted = next((a for a in reversed(records) if a["kind"] == "analysis_interpretation" and a["data"].get("analysis_spec_id") == new_spec), None)
                if interpreted is None:
                    offer(target, frozen["subject_id"], "analyze", ids)
                    posthoc_pending = True; break
                if not any(a["data"]["analysis_id"] == interpreted["data"]["analysis_id"] for a in reviews):
                    offer(target, frozen["subject_id"], "review_result", (*ids, interpreted["artifact_id"], interpreted["data"]["analysis_id"], interpreted["data"]["verification_id"]))
                    posthoc_pending = True; break
            if posthoc_pending: continue
            manifest = p.get("manifest")
            if not manifest or manifest["status"] != "accepted":
                result.extend(a for a in base if a["action"] not in {"wait", "cancel", "stop"})
                continue
            if p["no_progress"] >= 2: continue
            subject = target + ":study:" + manifest["plan_id"]
            own = [a for a in current if a["subject_id"] == subject]
            last = lambda kind: next((a for a in reversed(own) if a["kind"] == kind), None)
            proposal_inputs = tuple(manifest[k] for k in ("candidate_id", "selection_id", "method_id", "plan_id", "review_id"))
            spec, implementation = last("experiment_spec"), last("implementation")
            analysis_spec = next((a for a in reversed(own) if a["kind"] == "analysis_spec" and spec and a["task_id"] == spec["task_id"]), None)
            if not spec or not analysis_spec:
                offer(target, subject, "specify_experiment", proposal_inputs); continue
            common = (*proposal_inputs, spec["artifact_id"], analysis_spec["artifact_id"])
            if implementation is None:
                offer(target, subject, "implement", common); continue
            review = next((a for a in reversed(own) if a["kind"] == "implementation_review" and a["data"]["implementation_id"] == implementation["artifact_id"]), None)
            if review is None:
                offer(target, subject, "review_implementation", (*common, implementation["artifact_id"])); continue
            if review["data"]["verdict"] != "accepted":
                if view["study"]["technical_repairs_used"] < 2:
                    offer(target, subject, "repair_implementation", (*common, implementation["artifact_id"], review["artifact_id"]))
                continue
            output = next((a for a in reversed(own) if a["kind"] == "experiment_result" and a["data"].get("implementation_id") == implementation["artifact_id"]), None)
            if output is None:
                if view["study"]["environment_ready"] or spec["data"]["backend"] == "http_fixture":
                    offer(target, subject, "execute_experiment", (*common, implementation["artifact_id"], review["artifact_id"]))
                continue
            exploratory = last("result_informed_analysis")
            analysis_common = common
            active_spec = analysis_spec["artifact_id"]
            if exploratory and exploratory["data"].get("result_id") == output["artifact_id"]:
                active_spec = exploratory["data"]["spec_id"]
                analysis_common = tuple(key for key in common if key != analysis_spec["artifact_id"]) + (active_spec, exploratory["artifact_id"])
            interpretation = next((a for a in reversed(own) if a["kind"] == "analysis_interpretation" and a["data"]["result_id"] == output["artifact_id"]
                                   and a["data"]["analysis_spec_id"] == active_spec), None)
            if interpretation is None:
                offer(target, subject, "analyze", (*analysis_common, implementation["artifact_id"], output["artifact_id"])); continue
            scientific_review = next((a for a in reversed(own) if a["kind"] == "result_review" and a["data"]["analysis_id"] == interpretation["data"]["analysis_id"]), None)
            if scientific_review is None:
                offer(target, subject, "review_result", (*analysis_common, implementation["artifact_id"], output["artifact_id"], interpretation["artifact_id"], interpretation["data"]["analysis_id"], interpretation["data"]["verification_id"])); continue
            action = scientific_review["data"]["recommended_action"]
            if action == "repair_implementation" and view["study"]["technical_repairs_used"] < 2:
                offer(target, subject, action, (*common, implementation["artifact_id"], output["artifact_id"], scientific_review["artifact_id"]))
            elif action == "reanalyze" and not last("result_informed_analysis"):
                offer(target, subject, action, (*common, implementation["artifact_id"], output["artifact_id"], scientific_review["artifact_id"]))
        if not observation.pending_task_ids: result.append({"action": "stop"})
        return list({dump(a): a for a in result}.values())

    def _save_manifest(self, db, task, target_id):
        proposal = super()._save_manifest(db, task, target_id)
        records = self._head_records(db, target_id)
        outputs = [a for a in records if a["kind"] == "experiment_result"]
        if not any(a["kind"] in STUDY_ARTIFACTS for a in records): return proposal
        manifests = [a for a in records if a["kind"] == "manifest"]
        if not manifests: return proposal
        reviews = [a for a in records if a["kind"] == "result_review"]
        latest = reviews[-1] if reviews else None
        from .study_delivery import open_findings
        findings = open_findings(self, db, target_id)
        data = StudyManifest(proposal_manifest_id=manifests[-1]["artifact_id"],
            commitment_ids=tuple(r[0] for r in db.execute("SELECT commitment_id FROM study_commitments WHERE run_id=? ORDER BY rowid", (self.run_id,))),
            result_ids=tuple(a["artifact_id"] for a in outputs),
            analysis_ids=tuple(a["artifact_id"] for a in records if a["kind"] == "analysis_result"),
            verification_ids=tuple(a["artifact_id"] for a in records if a["kind"] == "verification"),
            review_ids=tuple(a["artifact_id"] for a in reviews), open_findings=findings,
            status="review_incomplete" if not latest or latest["data"]["verdict"] == "insufficient" else "open_issues" if findings or latest["data"]["verdict"] == "rejected" else "accepted",
            stop_reason=self._info(db)["stop_reason"]).model_dump(mode="json")
        if not any(a["kind"] == "study_manifest" and a["data"] == data for a in records):
            scoped = task.model_copy(update={"target_id": target_id, "subject_id": target_id + ":study"})
            self._put_proposal(db, scoped, "study_manifest", data)
        return proposal

    def _save_decision(self, db, root, decision, call_id):
        super()._save_decision(db, root, decision, call_id)
        if decision.draft.action == "stop":
            for row in db.execute("SELECT target_id FROM study_goals WHERE run_id=?", (self.run_id,)).fetchall():
                self._save_manifest(db, root, row[0])

    def inspect(self, kind, identity=None):
        mapping = {"study": "study_manifest", "spec": "experiment_spec", "analysis_spec": "analysis_spec",
                   "implementation": "implementation", "result": "experiment_result", "analysis": "analysis_result",
                   "verification": "verification", "result_review": "result_review"}
        if kind in {"resource", "commitment", "study_job", "repair"}:
            table, key = {"resource": ("study_resources", "resource_id"), "commitment": ("study_commitments", "commitment_id"),
                          "study_job": ("study_jobs", "commitment_id"), "repair": ("study_repairs", "task_id")}[kind]
            with self.workspace.connection() as db:
                rows = db.execute(f"SELECT * FROM {table} WHERE run_id=?" + (f" AND {key}=?" if identity else "") + " ORDER BY rowid", (self.run_id, identity) if identity else (self.run_id,)).fetchall()
                if identity and not rows: raise FrameworkError("unauthorized", "Study identity is outside this run")
                return [dict(r) for r in rows]
        if kind not in mapping: return super().inspect(kind, identity)
        records = super().inspect("proposal", identity)
        if identity:
            if records["kind"] != mapping[kind]: raise FrameworkError("invalid_inspection", "Artifact kind differs")
            return records
        return [a for a in records if a["kind"] == mapping[kind]]

    def snapshot(self):
        value = super().snapshot()
        value.update(studies=self.inspect("study"), commitments=self.inspect("commitment"), study_jobs=self.inspect("study_job"),
                     experiment_status="run" if self.inspect("result") else "not_run")
        return value


STUDY_ARTIFACTS = frozenset({"experiment_spec", "analysis_spec", "implementation", "implementation_review", "experiment_result",
    "analysis_result", "verification", "analysis_interpretation", "result_review", "study_manifest", "result_informed_analysis", "experimental_evidence"})


def create_study_run(workspace, profile_name, campaign_id, account_id="fake", scope_limit=None, rate_group="default"):
    from ..profiles.study import profile
    settings = profile(profile_name)
    public = {k: v for k, v in settings.items() if k not in {"private_data", "execution_requirements"}}
    initial = create_proposal_run(workspace, profile_name, campaign_id, account_id, scope_limit, rate_group, settings=public)
    repo = StudyRepository(workspace, initial.run_id)
    with workspace.transaction() as db:
        goal = repo._goal(db, "method")
        resources = {}
        for name, data in settings["private_data"].items():
            if name == "calibration" or not data: continue
            resources[name] = {}
            for purpose, payload in (("input", data["input_data"]), ("truth", data["evaluator_truth"])):
                ref = repo.blobs.put(payload)
                from ..resources.checks import check_json_resource
                from .blobs import canonical
                visibility = "evaluator" if purpose == "truth" else "executor"
                schema = {"type": "object"}
                if purpose == "input":
                    field = "subject_items" if settings["execution_requirements"]["backend"] == "http_fixture" else "datasets"
                    schema.update(required=[field], properties={field: {"type": "array", "minItems": 1, "items": {"type": "object"}}})
                prepared = check_json_resource(canonical(payload), ref.sha256, visibility=visibility,
                    consumer=visibility, schema=schema, purpose="study")
                identity = "resource-" + digest([repo.run_id, name, purpose, ref.sha256])[:24]
                body = {"resource_id": identity, "run_id": repo.run_id, "purpose": purpose,
                        "visibility": visibility, "dataset_partition": name,
                        "content": ref.model_dump(mode="json"), "checked": prepared["ready"], "preparation": prepared}
                db.execute("INSERT INTO study_resources VALUES (?,?,?)", (repo.run_id, identity, dump(body)))
                resources[name][purpose] = identity
        row = db.execute("SELECT value FROM metadata WHERE key='experiment_environment'").fetchone()
        environment = json.loads(row[0]) if row else None
        requirements = dict(settings["execution_requirements"])
        calibration = settings["private_data"].get("calibration", {}).get("observations", ())
        if calibration:
            import math
            if not all(type(x) in {float, int} and math.isfinite(x) for x in calibration):
                raise FrameworkError("invalid_resource", "Calibration observations must be finite numbers")
            ref = repo.blobs.put({"observations": list(calibration)})
            calibration_id = "resource-" + digest([repo.run_id, "calibration", ref.sha256])[:24]
            db.execute("INSERT INTO study_resources VALUES (?,?,?)", (repo.run_id, calibration_id, dump({
                "resource_id": calibration_id, "run_id": repo.run_id, "purpose": "calibration", "visibility": "worker",
                "content": ref.model_dump(mode="json"), "checked": True})))
            requirements.update(available_calibration_center=math.fsum(calibration)/len(calibration), calibration_resource_id=calibration_id)
        body = {"lineage_id": goal["lineage_id"], "execution_requirements": requirements,
                "resources": resources, "environment_id": environment.get("environment_id") if environment else None,
                "environment": environment}
        db.execute("INSERT INTO study_goals VALUES (?,?,?,?)", (repo.run_id, "method", goal["lineage_id"], dump(body)))
        # Capacity is cumulative and remains inherited by every later task.
        db.execute("UPDATE scopes SET call_limit=512 WHERE scope_id=?", (repo.run_id,))
        db.execute("UPDATE scopes SET call_limit=64 WHERE scope_id=?", (repo.run_id + ":policy",))
        root = repo._task(db, repo.run_id + ":policy")
        root = root.model_copy(update={"resources": root.resources.model_copy(update={"max_model_calls": 64})})
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(root), repo.run_id, root.task_id))
    return repo
