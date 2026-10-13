"""Budgeted experiment operations; backend facts precede scientific submission."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from ..domain.workspace import AdmissionWait, ExperimentSpec, JobObservation, Quote, Task
from .fake import BackendFull, FakeBackend


class JobService:
    def __init__(self, repository, backend=None, fault=None):
        from ..storage.resources import ResourceLedger

        self.repository = repository
        self.ledger = ResourceLedger(repository)
        self.backend = backend if backend is not None else FakeBackend(
            repository.workspace.root / "backends" / "fake-jobs.sqlite",
            clock=repository.workspace.clock)
        self.fault = fault

    def _task(self, task: Task, capability: str | None = None):
        if task.run_id != self.repository.run_id or self.repository.task(task.task_id) != task:
            raise FrameworkError("unauthorized_task", "Experiment task does not belong to this run.")
        if task.role != "experiment":
            raise FrameworkError("unauthorized_tool", "This task cannot operate experiments.")
        if capability is not None and capability not in task.allowed_capabilities:
            raise FrameworkError("unauthorized_tool", "This experiment capability is outside task authorization.")

    @staticmethod
    def _operation(task):
        return f"{task.task_id}/job"

    def _binding(self, task):
        self._task(task)
        binding = self.repository.job_binding(task.task_id)
        if binding is not None:
            spec = ExperimentSpec.model_validate(binding["spec"])
            observation = JobObservation.model_validate(binding["observation"])
            if (spec.task_id != task.task_id or spec.run_id != task.run_id
                    or observation.run_id != task.run_id
                    or observation.job_key != self._operation(task)
                    or binding["operation_id"] != self._operation(task)):
                raise FrameworkError("identity_conflict", "Experiment binding crosses a task or run boundary.")
        return binding

    def _observe(self, task, observation):
        if observation.run_id != task.run_id or observation.job_key != self._operation(task):
            raise FrameworkError("identity_conflict", "Backend returned another run's job.")
        return observation

    @staticmethod
    def _spec(task, spec):
        if spec.task_id != task.task_id or spec.run_id != task.run_id:
            raise FrameworkError("unauthorized_task", "Experiment specification crosses the task boundary.")
        if any(material not in task.materials for material in spec.dependencies):
            raise FrameworkError("unauthorized_material", "Experiment dependencies exceed task authorization.")

    def _restore_binding(self, task):
        operation_id = self._operation(task)
        if self.backend.lookup(operation_id) is None:
            return None
        row = self.ledger.row(operation_id)
        if (row["run_id"] != task.run_id or row["task_id"] != task.task_id
                or row["kind"] != "job" or row["phase"] not in {
                    "dispatching", "outcome_unknown", "received_unsettled", "received"}):
            raise FrameworkError("identity_conflict", "Backend job has no matching dispatched operation.")
        spec = ExperimentSpec.model_validate(row["request"]["spec"])
        self._spec(task, spec)
        observation = self._observe(task, self.backend.lookup(operation_id, spec))
        self.repository.bind_job(task, spec, observation)
        return observation

    def _allow_new_job(self, task):
        observation = self.repository.observe()
        if self.repository.is_cancelled(task.task_id):
            raise FrameworkError("cancelled", "Cancelled task cannot start a new experiment.")
        if observation.paused or observation.stopped:
            raise AdmissionWait("The run is paused or stopped; no new experiment may start.")

    def submit(self, task: Task, spec: ExperimentSpec) -> JobObservation:
        self._task(task, "experiment.submit")
        self._spec(task, spec)
        operation_id = self._operation(task)
        # prepare is idempotent and rejects any changed request or quote,
        # including a changed experiment identity under the same task.
        self.ledger.prepare(operation_id, task, request={"spec": spec.model_dump(mode="json")},
                            quote=Quote(cost_bound_microusd=spec.cost_bound_microusd,
                                        token_bound=0), kind="job")
        binding = self._binding(task)
        if binding is not None:
            if ExperimentSpec.model_validate(binding["spec"]) != spec:
                raise FrameworkError("identity_conflict", "Experiment specification changed after submission.")
            observation = self._observe(task, self.backend.status(binding["observation"]["job_id"]))
            self.repository.update_job(task, observation)
            return observation
        # Repair only facts already present at the backend. This remains safe
        # after pause/cancel/stop and never turns an unknown claim into a launch.
        restored = self._restore_binding(task)
        if restored is not None:
            return restored
        self._allow_new_job(task)
        claim = self.ledger.claim(operation_id)
        if claim.status == "waiting":
            raise AdmissionWait(claim.reason or "Experiment resources are unavailable.", claim.retry_at)
        try:
            self._allow_new_job(task)
        except FrameworkError as exc:
            if claim.status == "granted":
                self.ledger.not_sent(operation_id, str(exc))
            raise
        try:
            # Unlike an unknown model request, the backend explicitly accepts
            # this unique key idempotently. No new ledger hold is created here.
            observation = self._observe(task, self.backend.submit(operation_id, spec))
            if self.fault:
                self.fault("after_job_submit")
        except BackendFull as exc:
            self.ledger.not_sent(operation_id, str(exc))
            raise
        except BaseException:
            self.ledger.unknown(operation_id, "Experiment submission has no local binding.")
            raise
        self.repository.bind_job(task, spec, observation)
        return observation

    def status(self, task: Task) -> JobObservation | None:
        self._task(task, "experiment.status")
        binding = self._binding(task)
        if binding is None:
            return self._restore_binding(task)
        observation = self._observe(task, self.backend.status(binding["observation"]["job_id"]))
        self.repository.update_job(task, observation)
        return observation

    def _settle(self, task, observation):
        observation = self._observe(task, observation)
        if observation.status == "running" or observation.cost_microusd is None:
            raise FrameworkError("invalid_job_result", "Only a metered terminal job can settle its budget.")
        if self.fault:
            self.fault("after_job_collected")
        self.ledger.receive(self._operation(task), response=observation.model_dump(mode="json"),
                            cost_microusd=observation.cost_microusd)
        if self.fault:
            self.fault("after_job_settled")
        self.repository.update_job(task, observation)
        return self.repository.commit_job(task, observation)

    def collect(self, task: Task):
        self._task(task, "experiment.collect")
        binding = self._binding(task)
        if binding is None:
            raise FrameworkError("unknown_job", "This task has no bound experiment job.")
        observation = self.backend.collect(binding["observation"]["job_id"])
        return self._settle(task, observation)

    def cancel(self, task: Task) -> JobObservation:
        self._task(task, "experiment.cancel")
        binding = self._binding(task)
        if binding is None:
            raise FrameworkError("unknown_job", "This task has no bound experiment job.")
        observation = self.backend.cancel(binding["observation"]["job_id"])
        self._settle(task, observation)
        return observation
