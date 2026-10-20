"""Frozen commitments, raw execution facts and deterministic analysis records."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob, Receipt
from ..domain.execution import ExperimentCommitment, ExecutionRequest, ExperimentSpec, ImplementationArtifact, ResourceManifest, ResourceFile
from ..domain.analysis import AnalysisSpec, AnalysisResult, VerificationReport
from .run_repository import dump
from .science_sources import digest


class StudyExecution:
    def _resource(self, db, identity):
        row = db.execute("SELECT data FROM study_resources WHERE run_id=? AND resource_id=?", (self.run_id, identity)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Resource is outside this run")
        record = json.loads(row[0])
        ref = ScopedBlob.model_validate(record["content"])
        self.blobs.get(ref)
        return record

    def _commitment(self, db, identity):
        row = db.execute("SELECT data FROM study_commitments WHERE run_id=? AND commitment_id=?", (self.run_id, identity)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Commitment is outside this run")
        return ExperimentCommitment.model_validate_json(row[0])

    def _commitment_for_task(self, db, task):
        self._check_task(db, task)
        if task.work_kind != "execute_experiment": raise FrameworkError("unauthorized", "Only execution tasks bind external jobs")
        row = db.execute("SELECT data FROM study_commitments WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
        if row is None: raise FrameworkError("unbound_commitment", "Task has no approved frozen experiment")
        return ExperimentCommitment.model_validate_json(row[0])

    def _freeze_commitment(self, db, task, package):
        from .study_submission import IMPLEMENTATION_COVERAGE
        inputs = [self._any_artifact(db, key) for key in task.input_artifact_ids]
        def one(kind):
            values = [a for a in inputs if a["kind"] == kind and a["current"]]
            if len(values) != 1: raise FrameworkError("commitment_gap", f"Execution requires exactly one current {kind}")
            return values[0]
        spec, analysis, code, review = (one(k) for k in ("experiment_spec", "analysis_spec", "implementation", "implementation_review"))
        method, plan, candidate = (one(k) for k in ("method", "plan", "candidate"))
        value = review["data"]
        if value["verdict"] != "accepted" or not IMPLEMENTATION_COVERAGE <= set(value["coverage"]) or any(f["blocking"] for f in value["findings"]):
            raise FrameworkError("unreviewed_execution", "Execution requires complete independent implementation review")
        if (value["spec_id"], value["analysis_spec_id"], value["implementation_id"]) != (spec["artifact_id"], analysis["artifact_id"], code["artifact_id"]):
            raise FrameworkError("unbound_review", "Review does not cover exact executable versions")
        if review["task_id"] in {code["task_id"], spec["task_id"]}: raise FrameworkError("unauthorized", "Author cannot approve execution")
        definition = ExperimentSpec.model_validate(spec["data"])
        goal = self._study_goal(db, task.target_id)
        if definition.backend == "docker" and not goal.get("environment_id"):
            raise FrameworkError("environment_unprepared", "An explicitly prepared frozen CPU environment is required")
        resources = [self._resource(db, key) for key in definition.data_resource_ids]
        if any(r["visibility"] != "executor" or not r["checked"] for r in resources):
            raise FrameworkError("resource_scope", "Executor resources are unprepared or contain evaluator-only truth")
        evaluators = [self._resource(db, goal["resources"][r["dataset_partition"]]["truth"]) for r in resources]
        if any(r["visibility"] != "evaluator" for r in evaluators):
            raise FrameworkError("resource_scope", "Evaluation requires an explicitly private frozen outcome resource")
        for row in db.execute("SELECT data FROM study_commitments WHERE run_id=?", (self.run_id,)):
            previous = ExperimentCommitment.model_validate_json(row[0])
            if (previous.candidate_id, previous.plan_id) != (candidate["artifact_id"], plan["artifact_id"]) and package.exposed_result_ids:
                prior = [self._resource(db, key) for key in previous.resource_ids]
                old_vectors = {dump(dataset.get("observations")) for r in prior
                    for dataset in self.blobs.get(ScopedBlob.model_validate(r["content"])).get("datasets", ())}
                new_vectors = {dump(dataset.get("observations")) for r in resources
                    for dataset in self.blobs.get(ScopedBlob.model_validate(r["content"])).get("datasets", ())}
                if old_vectors & new_vectors or {r["content"]["sha256"] for r in prior} & {r["content"]["sha256"] for r in resources}:
                    raise FrameworkError("reused_validation_data", "A scientific revision requires new validation observations, not renamed samples")
        exact = {"candidate": candidate, "method": method, "plan": plan, "spec": spec, "analysis": analysis, "implementation": code, "review": review}
        problem_fingerprint = digest(self._goal(db, task.target_id)["problem"])
        manifest = ResourceManifest(files=tuple(ResourceFile(name=r["resource_id"], content=ScopedBlob.model_validate(r["content"]),
            visibility=r["visibility"], media_type="application/json") for r in (*resources, *evaluators)),
            environment_id=goal.get("environment_id") or "explicit-local-http-fixture",
            dependency_lock=goal["environment"]["identity"]["dependency_lock"] if goal.get("environment") else "typed-subject-protocol/v1",
            checks=("content_hash", "run_ownership", "declared_access_scope", "prepared_environment"), ready=True)
        fingerprint = digest({"versions": {k: (v["artifact_id"], v["content_hash"]) for k, v in exact.items()},
            "resources": resources, "evaluator_resources": evaluators,
            "environment": goal.get("environment"), "resource_manifest": manifest.model_dump(mode="json"),
            "problem_fingerprint": problem_fingerprint, "backend": definition.backend})
        identity = "commitment-" + digest([self.run_id, task.goal_lineage_id, fingerprint])[:32]
        commitment = ExperimentCommitment(commitment_id=identity, run_id=self.run_id, lineage_id=task.goal_lineage_id,
            candidate_id=candidate["artifact_id"], method_id=method["artifact_id"], plan_id=plan["artifact_id"],
            spec_id=spec["artifact_id"], analysis_spec_id=analysis["artifact_id"], implementation_id=code["artifact_id"],
            resource_ids=definition.data_resource_ids, evaluator_resource_ids=tuple(r["resource_id"] for r in evaluators),
            resource_manifest=manifest,
            review_id=review["artifact_id"], fingerprint=fingerprint,
            problem_fingerprint=problem_fingerprint,
            result_informed=bool(package.exposed_result_ids), exposed_result_ids=package.exposed_result_ids)
        old = db.execute("SELECT data,task_id FROM study_commitments WHERE run_id=? AND commitment_id=?", (self.run_id, identity)).fetchone()
        if old:
            if old[0] != dump(commitment) or old[1] != task.task_id:
                raise FrameworkError("duplicate_experiment", "Identical frozen execution already has a task and cannot be relaunched")
        else:
            db.execute("INSERT INTO study_commitments VALUES (?,?,?,?,?)", (self.run_id, identity, task.task_id, fingerprint, dump(commitment)))

    def execution_request(self, task):
        with self.workspace.connection() as db:
            commitment = self._commitment_for_task(db, task)
            spec = ExperimentSpec.model_validate(self._proposal_record(db, commitment.spec_id)["data"])
            code = ImplementationArtifact.model_validate(self._proposal_record(db, commitment.implementation_id)["data"])
            if len(commitment.resource_ids) != 1: raise FrameworkError("unsupported_resource", "This backend requires one explicit JSON input bundle")
            resource = self._resource(db, commitment.resource_ids[0])
            data = self.blobs.get(ScopedBlob.model_validate(resource["content"]))
            permitted = {"datasets", "parameters", "random_streams", "subject_items", "subjects", "rounds", "conditions"}
            if not isinstance(data, dict) or set(data) - permitted:
                raise FrameworkError("resource_scope", "Execution input contains fields outside the explicit data contract")
            def private_fields(value):
                if isinstance(value, dict):
                    return bool(set(value) & {"truth", "evaluator_truth", "reference", "reference_answer"}) or any(private_fields(v) for v in value.values())
                return isinstance(value, list) and any(private_fields(v) for v in value)
            if private_fields(data): raise FrameworkError("resource_scope", "Evaluator-only fields cannot enter actual execution input")
            payload = dict(data, parameters=spec.parameters, groups=list(spec.groups), repetitions=spec.repetitions,
                           random_streams=list(spec.random_streams))
            if private_fields(payload): raise FrameworkError("resource_scope", "Private fields cannot be injected by final execution parameters")
            for kind, fields in (("datasets", {"unit_id", "observations"}), ("subject_items", {"item_id", "prompt", "context"}), ("conditions", {"group", "context"})):
                if any(not isinstance(item, dict) or set(item) - fields for item in data.get(kind, ())):
                    raise FrameworkError("resource_scope", "Nested execution data exceeds its field whitelist")
            goal = self._study_goal(db, task.target_id)
            return ExecutionRequest(run_id=self.run_id, job_key=commitment.commitment_id,
                commitment_id=commitment.commitment_id, fingerprint=commitment.fingerprint,
                spec=spec, implementation=code, input_data=payload,
                environment_id=goal.get("environment_id") or "local-http-fixture")

    def bind_study_job(self, task, request, observation, operation_id):
        with self.workspace.transaction() as db:
            commitment = self._commitment_for_task(db, task)
            if (request.run_id, observation.run_id, request.commitment_id, observation.job_key) != (self.run_id, self.run_id, commitment.commitment_id, commitment.commitment_id):
                raise FrameworkError("job_scope", "External job binding differs from this run's commitment")
            old = db.execute("SELECT request,operation_id FROM study_jobs WHERE run_id=? AND commitment_id=?", (self.run_id, commitment.commitment_id)).fetchone()
            if old and tuple(old) != (dump(request), operation_id): raise FrameworkError("identity_conflict", "Job request changed after freezing")
            if old:
                db.execute("UPDATE study_jobs SET observation=? WHERE run_id=? AND commitment_id=?", (dump(observation), self.run_id, commitment.commitment_id))
            else:
                db.execute("INSERT INTO study_jobs VALUES (?,?,?,?,?,?)", (self.run_id, commitment.commitment_id, task.task_id, operation_id, dump(request), dump(observation)))

    def study_binding(self, task):
        with self.workspace.connection() as db:
            self._check_task(db, task)
            row = db.execute("SELECT * FROM study_jobs WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
            return dict(row) if row else None

    def commit_collection(self, task, collected, operation_ids):
        raw = self.blobs.put(collected)
        with self.workspace.transaction() as db:
            commitment = self._commitment_for_task(db, task)
            prior = self._receipt(db, task.task_id)
            if prior: return prior
            observation = collected["observation"]
            if observation["run_id"] != self.run_id or observation["job_key"] != commitment.commitment_id:
                raise FrameworkError("job_scope", "Collected output belongs to a different experiment")
            if observation["status"] not in {"succeeded", "failed", "cancelled", "unknown", "irrecoverable"}:
                raise FrameworkError("job_not_terminal", "Cannot publish an in-progress execution as a result")
            dependencies = (commitment.candidate_id, commitment.method_id, commitment.plan_id, commitment.spec_id, commitment.analysis_spec_id, commitment.implementation_id, commitment.review_id)
            stale = any(not self._any_artifact(db, key)["current"] for key in dependencies)
            costs = [self._operation(db, key, task.task_id)["cost"] for key in operation_ids]
            data = {"commitment_id": commitment.commitment_id, "job_id": observation["job_id"],
                "execution_status": observation["status"], "raw": raw.model_dump(mode="json"),
                "exit_code": observation.get("exit_code"), "cancellation": {"requested": observation.get("cancel_requested", False)},
                "resource_usage": collected.get("resource_usage", {}), "cost_microusd": sum(costs) if costs and all(x is not None for x in costs) else None,
                "implementation_id": commitment.implementation_id, "analysis_spec_id": commitment.analysis_spec_id,
                "input_stale": stale, "diagnostic": observation.get("diagnostic")}
            identity = self._put_proposal(db, task, "experiment_result", data,
                family_id=f"{task.target_id}:{task.subject_id}:experiment_result:{commitment.commitment_id}")
            self._bind_historical(db, identity, dependencies)
            receipt = Receipt(commit_id=task.task_id + ":result", run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, status="stale" if stale else "recorded", dependencies=(),
                content=self.blobs.put({"artifact_ids": [identity], "raw": raw.model_dump(mode="json")}),
                reason="Execution retained; scientific inputs changed while job was running" if stale else None)
            db.execute("INSERT INTO study_collections VALUES (?,?,?)", (self.run_id, commitment.commitment_id, dump(data)))
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task.task_id, task.target_id, digest(collected), dump(receipt)))
            if operation_ids: self._consume(db, task.task_id, operation_ids, receipt.commit_id)
            self._event(db, task.task_id, "stale" if stale else "committed", receipt.commit_id)
            return receipt

    def prepare_analysis(self, task):
        if task.work_kind not in {"analyze", "reanalyze"}: raise FrameworkError("unauthorized", "Task cannot invoke analysis preparation")
        with self.workspace.connection() as db:
            self._check_task(db, task)
            identities = [self._analysis_identity(task, kind)[0] for kind in ("analysis_result", "verification")]
            if all(self._is_proposal(db, key) for key in identities): return [self._any_artifact(db, key) for key in identities]
            inputs = [self._any_artifact(db, key) for key in task.input_artifact_ids]
            output = next(a for a in inputs if a["kind"] == "experiment_result")
            commitment = self._commitment(db, output["data"]["commitment_id"])
            if commitment.problem_fingerprint != digest(self._goal(db, task.target_id)["problem"]):
                raise FrameworkError("stale_dependency", "Historical experiment cannot answer a different research problem")
            definitions = [a for a in inputs if a["kind"] == "analysis_spec"]
            if len(definitions) != 1: raise FrameworkError("analysis_scope", "Analysis requires one exact definition")
            definition = definitions[0]
            if definition["artifact_id"] != commitment.analysis_spec_id:
                linked = [a for a in inputs if a["kind"] == "result_informed_analysis" and a["data"]["spec_id"] == definition["artifact_id"]]
                if not linked: raise FrameworkError("analysis_scope", "Changed analysis lacks an explicit result-informed version")
            spec = AnalysisSpec.model_validate(definition["data"])
            execution = ExperimentSpec.model_validate(self._proposal_record(db, commitment.spec_id)["data"])
            raw = self.blobs.get(ScopedBlob.model_validate(output["data"]["raw"]))
            resource = self._resource(db, commitment.resource_ids[0])
            if len(commitment.evaluator_resource_ids) != 1: raise FrameworkError("analysis_scope", "Analysis requires one frozen private evaluation resource")
            truth_resource = self._resource(db, commitment.evaluator_resource_ids[0])
            truth = self.blobs.get(ScopedBlob.model_validate(truth_resource["content"]))
            frozen_input = self.blobs.get(ScopedBlob.model_validate(resource["content"]))
        records = (raw.get("output") or {}).get("observations", [])
        from ..analysis.primary import calculate
        from ..analysis.verification import verify
        from ..analysis.rules import UnsupportedAnalysis
        try:
            calculation = calculate(spec, records, truth)
            verification = verify(spec, records, truth, calculation)
        except UnsupportedAnalysis as error:
            calculation = AnalysisResult(data_status="insufficient", included_units=(), excluded_units={}, units=(), n=0,
                scientific_observation="not_assessable", diagnostics=(str(error),))
            verification = VerificationReport(status="unsupported", reference=None, coverage=(), mismatches=(str(error),), implementation_version="unsupported")
        # Complete disappearance of both paired rows cannot be inferred by a
        # statistic alone. Compare actual records with the frozen experiment grid.
        from collections import Counter
        if execution.backend == "docker":
            units = [x["unit_id"] for x in frozen_input.get("datasets", ())]
            keys = ("unit_id", "group", "repetition")
            expected = Counter((unit, group, rep) for unit in units for group in execution.groups for rep in range(execution.repetitions))
        else:
            units = [x["item_id"] for x in frozen_input.get("subject_items", ())]
            keys = ("unit_id", "group", "repetition", "subject", "round")
            expected = Counter((unit, group, rep, subject, turn) for unit in units for group in execution.groups
                for rep in range(execution.repetitions) for subject in execution.parameters["subjects"] for turn in range(execution.parameters["rounds"]))
        if units:
            observed = Counter(tuple(r.get(key) for key in keys) for r in records if isinstance(r, dict))
            if expected != observed:
                calculation = calculation.model_copy(update={"data_status": "invalid", "scientific_observation": "not_assessable", "diagnostics": (*calculation.diagnostics, "frozen_grid_mismatch")})
                verification = verification.model_copy(update={"status": "incomplete", "mismatches": (*verification.mismatches, "frozen_grid_mismatch")})
        if output["data"]["execution_status"] != "succeeded":
            calculation = calculation.model_copy(update={"data_status": "invalid", "scientific_observation": "not_assessable", "diagnostics": (*calculation.diagnostics, "execution_not_succeeded")})
            verification = verification.model_copy(update={"status": "incomplete"})
        with self.workspace.transaction() as db:
            self._check_task(db, task)
            if all(self._is_proposal(db, key) for key in identities): return [self._any_artifact(db, key) for key in identities]
            for kind, value in (("analysis_result", calculation), ("verification", verification)):
                identity, family = self._analysis_identity(task, kind)
                actual = self._put_proposal(db, task, kind, value.model_dump(mode="json"), family_id=family)
                if actual != identity: raise FrameworkError("identity_conflict", "Derived analysis identity changed")
                self._bind_historical(db, actual, (output["artifact_id"], definition["artifact_id"]))
                if kind == "verification": self._bind_historical(db, actual, (identities[0],))
            db.execute("INSERT OR IGNORE INTO study_exposures VALUES (?,?,?)", (self.run_id, task.task_id, output["artifact_id"]))
            return [self._any_artifact(db, key) for key in identities]

    def _analysis_spec_binding(self, db, analysis_id):
        for row in db.execute("SELECT dependency_id FROM proposal_dependencies WHERE run_id=? AND artifact_id=? AND kind='historical_binding'", (self.run_id, analysis_id)):
            if self._proposal_record(db, row[0])["kind"] == "analysis_spec": return row[0]
        raise FrameworkError("unbound_analysis", "Stored calculation lacks its exact analysis specification")

    def _check_calculation_binding(self, db, result_id, analysis_id, verification_id):
        def bindings(identity):
            return {r[0] for r in db.execute("SELECT dependency_id FROM proposal_dependencies WHERE run_id=? AND artifact_id=? AND kind='historical_binding'", (self.run_id, identity))}
        if (result_id not in bindings(analysis_id) or not {result_id, analysis_id} <= bindings(verification_id) or
                self._analysis_spec_binding(db, analysis_id) != self._analysis_spec_binding(db, verification_id)):
            raise FrameworkError("unbound_analysis", "Raw result, exact calculation and independent verification bindings differ")

    def _validate_subject_request(self, db, task, request):
        from ..providers.subject import SubjectRequest
        commitment = self._commitment_for_task(db, task)
        definition = ExperimentSpec.model_validate(self._proposal_record(db, commitment.spec_id)["data"])
        if definition.backend != "http_fixture": raise FrameworkError("unauthorized", "This experiment has no Subject transport permission")
        goal = self._study_goal(db, task.target_id)
        endpoint = goal.get("execution_requirements", {}).get("subject_endpoint")
        if not endpoint or request.get("endpoint") != endpoint:
            raise FrameworkError("unauthorized", "Only the exact explicitly configured local test service may receive requests")
        subject = SubjectRequest.model_validate(request["request"])
        import base64
        from ..providers.subject import SubjectTransport
        actual_wire = SubjectTransport(endpoint).prepare(subject)
        if (request.get("wire_base64") != base64.b64encode(actual_wire).decode("ascii") or
                request.get("slot") != {key: getattr(subject, key) for key in ("item_id", "condition", "repetition", "subject", "round")}):
            raise FrameworkError("subject_scope", "Prepared wire bytes or stable request slot differ from the authorized request")
        resource = self._resource(db, commitment.resource_ids[0])
        data = self.blobs.get(ScopedBlob.model_validate(resource["content"]))
        item = next((x for x in data.get("subject_items", ()) if x["item_id"] == subject.item_id), None)
        if item is None or subject.prompt != item["prompt"] or subject.condition not in definition.groups or subject.repetition >= definition.repetitions:
            raise FrameworkError("subject_scope", "Subject payload expands the approved item, group or replication grid")
        condition_context = next((entry["context"] for entry in data.get("conditions", ()) if entry["group"] == subject.condition), None)
        allowed_context = tuple(item.get("context", ())) + ((condition_context,) if condition_context else ())
        if tuple(subject.context) != allowed_context:
            raise FrameworkError("subject_scope", "Subject context is outside the input whitelist")
        subjects = definition.parameters.get("subjects", ())
        rounds = definition.parameters.get("rounds")
        if subject.subject not in subjects or type(rounds) is not int or not 0 <= subject.round < rounds:
            raise FrameworkError("subject_scope", "Subject identity or round is outside the frozen grid")
        expected_rounds = list(range(subject.round)) if definition.parameters.get("history") == "same_condition_previous_rounds" else []
        if [x.round for x in subject.history] != expected_rounds:
            raise FrameworkError("subject_scope", "Visible history differs from the frozen history rule")
        for previous in subject.history:
            slot = {k: getattr(previous, k) for k in ("item_id", "condition", "repetition", "subject", "round")}
            operation = commitment.commitment_id + "/subject/" + digest(slot)
            row = self._operation(db, operation, task.task_id)
            if not row["response_ref"]: raise FrameworkError("outcome_unknown", "Dependent round lacks a saved response")
            import base64
            raw = self.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
            if previous.response != base64.b64decode(raw["response_base64"]).decode("utf-8"):
                raise FrameworkError("subject_scope", "History is not the exact authorized saved response")
