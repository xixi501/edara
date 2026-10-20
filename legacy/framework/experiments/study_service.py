"""External study effects behind the existing ledger and graph-owned execution."""
from __future__ import annotations
import asyncio
import base64
import json
from ..domain.contracts import FrameworkError
from ..domain.execution import BackendObservation, ExecutionRequest
from ..domain.workspace import AdmissionWait, Quote
from ..providers.subject import SubjectRequest, SubjectHistory, SubjectTransport
from ..storage.resources import ResourceLedger
from .subject_service import SubjectService


class StudyJobService:
    def __init__(self, repository, backend=None, fault=None):
        self.repo, self.backend, self.fault = repository, backend, fault
        self.ledger = ResourceLedger(repository)

    def _hook(self, name, key):
        if self.fault: self.fault(name, key)

    def _docker(self, task):
        if self.backend is None:
            from .docker_backend import DockerBackend
            from ..resources.docker_environment import DockerConfig
            with self.repo.workspace.connection() as db:
                goal = self.repo._study_goal(db, task.target_id)
            environment = goal.get("environment")
            if environment is None: raise FrameworkError("environment_unprepared", "Explicit CPU environment is not configured")
            config = DockerConfig.model_validate(environment["config"])
            self.backend = DockerBackend(self.repo.workspace.root / "backends" / "docker", config)
        return self.backend

    def submit(self, task, spec=None):
        request = self.repo.execution_request(task)
        if request.spec.backend == "http_fixture": return asyncio.run(self._submit_api(task, request))
        backend = self._docker(task)
        key = request.commitment_id + "/job"
        body = {"commitment_id": request.commitment_id, "resource_key": "docker:" + backend.config.endpoint,
                "request": request.model_dump(mode="json")}
        self.ledger.prepare(key, task, body, Quote(), kind="job")
        claim = self.ledger.claim(key)
        if claim.status == "waiting": raise AdmissionWait(claim.reason or "Experiment resources unavailable", claim.retry_at)
        if claim.status == "received":
            return BackendObservation.model_validate(self.ledger.row(key)["response"]["observation"])
        # Docker's stable name + persisted create/start intents provide recovery;
        # this does not authorize resending an unknown model or HTTP request.
        if self.repo.is_cancelled(task.task_id): raise FrameworkError("cancelled", "Execution task was cancelled")
        if self.repo.observe().paused: raise AdmissionWait("Run paused before container creation")
        observation = backend.prepare(request)
        self._hook("after_container_prepared", task.task_id)
        self.repo.bind_study_job(task, request, observation, key)
        if self.repo.observe().paused: raise AdmissionWait("Run paused before container start")
        if observation.status == "created": observation = backend.start(request.job_key)
        self._hook("after_container_started", task.task_id)
        self.repo.bind_study_job(task, request, observation, key)
        if observation.status == "unknown": self.ledger.unknown(key, observation.diagnostic or "Container start outcome unknown")
        return observation

    def status(self, task):
        binding = self.repo.study_binding(task)
        if binding is None: return None
        request = ExecutionRequest.model_validate_json(binding["request"])
        if request.spec.backend == "http_fixture": return BackendObservation.model_validate_json(binding["observation"])
        observation = self._docker(task).status(request.job_key)
        self.repo.bind_study_job(task, request, observation, binding["operation_id"])
        return observation

    def collect(self, task):
        prior = self.repo.receipt(task.task_id)
        if prior: return prior
        binding = self.repo.study_binding(task)
        if binding is None: raise FrameworkError("missing_job", "Experiment has no saved backend binding")
        request = ExecutionRequest.model_validate_json(binding["request"])
        if request.spec.backend == "http_fixture":
            collected, operations = self._collect_api(task, request, BackendObservation.model_validate_json(binding["observation"]))
        else:
            key = binding["operation_id"]
            row = self.ledger.row(key)
            collected = row["response"]
            if collected is None:
                observation = self.status(task)
                if observation.status in {"unknown", "irrecoverable"}:
                    collected = {"observation": observation.model_dump(mode="json"), "output": None,
                        "stdout": "", "stderr": "", "files": {}, "resource_usage": {"status": "unknown"}}
                    # No terminal confirmation: retain conservative money/slot.
                    self.ledger.unknown(key, observation.diagnostic or observation.status)
                else:
                    collected = self._docker(task).collect(request.job_key).model_dump(mode="json")
                    self.ledger.capture(key, collected)
                    self._hook("after_job_response_saved", task.task_id)
            if collected["observation"]["status"] in {"succeeded", "failed", "cancelled"}:
                self.ledger.receive(key, collected, 20)
                self._hook("after_job_settlement", task.task_id)
                operations = (key,)
            else: operations = ()
        receipt = self.repo.commit_collection(task, collected, operations)
        self._hook("after_experiment_commit", task.task_id)
        return receipt

    def cancel(self, task):
        binding = self.repo.study_binding(task)
        if binding is None: raise FrameworkError("missing_job", "No original job can be cancelled")
        request = ExecutionRequest.model_validate_json(binding["request"])
        if request.spec.backend == "http_fixture":
            previous = BackendObservation.model_validate_json(binding["observation"])
            observation = previous.model_copy(update={"cancel_requested": True})
        else:
            observation = self._docker(task).cancel(request.job_key)
        self.repo.bind_study_job(task, request, observation, binding["operation_id"])
        if observation.status in {"succeeded", "failed", "cancelled"}: self.collect(task)
        return observation

    async def _submit_api(self, task, request):
        with self.repo.workspace.connection() as db:
            goal = self.repo._study_goal(db, task.target_id)
        transport = SubjectTransport(goal["execution_requirements"]["subject_endpoint"], timeout_seconds=5)
        service = SubjectService(self.repo, transport, self.fault)
        protocol = self._api_protocol(request)
        subjects, rounds = protocol["subjects"], protocol["rounds"]
        failures, waits = [], []
        semaphore = asyncio.Semaphore(2)

        async def sequence(item, condition, repetition, subject):
            async with semaphore:
                history = []
                condition_context = next((entry["context"] for entry in protocol["conditions"] if entry["group"] == condition), None)
                context = tuple(item.get("context", ())) + ((condition_context,) if condition_context else ())
                for turn in range(rounds):
                    payload = SubjectRequest(item_id=item["item_id"], prompt=item["prompt"], condition=condition,
                        repetition=repetition, subject=subject, round=turn, context=context,
                        history=tuple(history) if protocol["history"] == "same_condition_previous_rounds" else ())
                    slot = {key: getattr(payload, key) for key in ("item_id", "condition", "repetition", "subject", "round")}
                    try:
                        response = await service.invoke(task, slot, payload)
                        raw = self.ledger.row(response["operation_id"])["response"]
                        history.append(SubjectHistory(**slot, response=base64.b64decode(raw["response_base64"]).decode("utf-8")))
                    except AdmissionWait as error:
                        waits.append(error); return
                    except FrameworkError as error:
                        failures.append({"slot": slot, "code": error.code, "reason": str(error)}); return

        await asyncio.gather(*(sequence(item, group, rep, subject)
            for item in request.input_data["subject_items"] for group in request.spec.groups
            for rep in range(request.spec.repetitions) for subject in subjects))
        if waits: raise waits[0]
        status = "unknown" if any(f["code"] == "outcome_unknown" for f in failures) else "failed" if failures else "succeeded"
        observation = BackendObservation(run_id=self.repo.run_id, job_key=request.job_key, job_id="http-" + request.job_key,
            backend="http_fixture", status=status, exit_code=0 if not failures else None,
            diagnostic=json.dumps(failures) if failures else None, facts={"request_failures": failures})
        self.repo.bind_study_job(task, request, observation, "")
        return observation

    @staticmethod
    def _api_protocol(request):
        code = request.implementation
        if code.entrypoint != "protocol.json" or code.dependencies or len(code.files) != 1 or code.files[0].path != code.entrypoint:
            raise FrameworkError("unsupported_implementation", "HTTP studies execute an explicitly reviewed typed protocol manifest")
        try: protocol = json.loads(code.files[0].text)
        except ValueError as error: raise FrameworkError("invalid_implementation", "Subject protocol is not valid JSON") from error
        expected = {name: request.spec.parameters[name] for name in ("subjects", "rounds", "history")}
        expected.update(conditions=request.spec.parameters["subject_protocol"]["conditions"],
            request_fields=["item_id", "prompt", "condition", "repetition", "subject", "round", "context", "history"])
        if protocol != expected or protocol["conditions"] != request.input_data["conditions"]:
            raise FrameworkError("unbound_implementation", "Actual Subject protocol differs from reviewed schedule or authorized contexts")
        return protocol

    def _collect_api(self, task, request, observation):
        rows = [r for r in self.ledger.rows() if r["task_id"] == task.task_id and r["kind"] == "subject"]
        records, operations = [], []
        for row in rows:
            if row["response"] is None: continue
            operations.append(row["operation_id"])
            try: value = json.loads(base64.b64decode(row["response"]["response_base64"]))
            except (ValueError, UnicodeDecodeError): continue
            slot = row["request"]["slot"]
            records.append({"unit_id": slot["item_id"], "group": slot["condition"], "repetition": slot["repetition"],
                "subject": slot["subject"], "round": slot["round"], "value": value.get("probability"), "value_unit": "probability"})
        return {"observation": observation.model_dump(mode="json"), "output": {"observations": records},
            "stdout": "", "stderr": "", "files": {}, "resource_usage": {"actual_requests": sum(r["send_count"] for r in rows)}}, tuple(operations)
