"""Lost bindings must remain recoverable without reviving cancelled work."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import Claim, ExperimentSpec, Task
from edara.framework.experiments.fake import FakeBackend
from edara.framework.experiments.service import JobService


def service(tmp_path, state):
    task = Task(task_id="task-a", run_id="run-a", parent_task_id="root", target_id="a",
                goal="synthetic experiment", role="experiment", budget_scope_id="scope",
                account_id="fake", materials=(), allowed_capabilities=(
                    "experiment.submit", "experiment.status", "experiment.collect", "experiment.cancel"))
    spec = ExperimentSpec(experiment_id="experiment-a", run_id="run-a", task_id="task-a", dependencies=())
    repository = SimpleNamespace(run_id="run-a", task=Mock(return_value=task),
        job_binding=Mock(return_value=None), bind_job=Mock(), update_job=Mock(), commit_job=Mock(),
        observe=Mock(return_value=SimpleNamespace(paused=state == "paused", stopped=state == "stopped")),
        is_cancelled=Mock(return_value=state == "cancelled"))
    row = {"run_id": task.run_id, "task_id": task.task_id, "kind": "job", "phase": "outcome_unknown",
           "request": {"spec": spec.model_dump(mode="json")}}
    instance = object.__new__(JobService)
    instance.repository = repository
    instance.ledger = SimpleNamespace(prepare=Mock(), claim=Mock(), row=Mock(return_value=row),
                                     receive=Mock(), not_sent=Mock())
    instance.backend = FakeBackend(tmp_path / "jobs.sqlite", clock=lambda: 0)
    instance.fault = None
    return instance, task, spec


@pytest.mark.parametrize("state", ["paused", "cancelled", "stopped"])
def test_unknown_unstarted_job_cannot_launch_after_authorization_stops(tmp_path, state):
    jobs, task, spec = service(tmp_path, state)
    assert jobs.status(task) is None
    with pytest.raises(FrameworkError) as caught:
        jobs.submit(task, spec)
    assert caught.value.code == ("cancelled" if state == "cancelled" else "resource_wait")
    jobs.ledger.claim.assert_not_called()
    jobs.repository.bind_job.assert_not_called()
    assert jobs.backend.launch_count() == 0


@pytest.mark.parametrize("state", ["paused", "cancelled", "stopped"])
def test_status_restores_lost_binding_and_allows_existing_job_cancellation(tmp_path, state):
    jobs, task, spec = service(tmp_path, state)
    backend_observation = jobs.backend.submit("task-a/job", spec)
    jobs.backend.submit = Mock(side_effect=AssertionError("Recovery must not call submit"))
    assert jobs.status(task) == backend_observation
    jobs.repository.bind_job.assert_called_once_with(task, spec, backend_observation)
    jobs.ledger.prepare.assert_not_called()
    jobs.ledger.claim.assert_not_called()
    jobs.repository.job_binding.return_value = {
        "spec": spec.model_dump(mode="json"), "observation": backend_observation.model_dump(mode="json"),
        "operation_id": "task-a/job"}
    cancelled = jobs.cancel(task)
    assert cancelled.status == "cancelled"
    jobs.ledger.receive.assert_called_once_with("task-a/job", response=cancelled.model_dump(mode="json"),
                                              cost_microusd=20)
    jobs.repository.commit_job.assert_called_once_with(task, cancelled)
    assert jobs.backend.launch_count() == 1


def test_status_refuses_backend_spec_conflicting_with_saved_request(tmp_path):
    jobs, task, spec = service(tmp_path, "cancelled")
    jobs.backend.submit("task-a/job", spec.model_copy(update={"payload": "another definition"}))
    with pytest.raises(FrameworkError) as caught:
        jobs.status(task)
    assert caught.value.code == "identity_conflict"
    jobs.repository.bind_job.assert_not_called()
    assert jobs.backend.launch_count() == 1


def test_pause_after_new_claim_releases_proven_unsent_reservation(tmp_path):
    jobs, task, spec = service(tmp_path, "active")
    jobs.repository.observe.side_effect = [SimpleNamespace(paused=False, stopped=False),
                                           SimpleNamespace(paused=True, stopped=False)]
    jobs.ledger.claim.return_value = Claim(status="granted", operation_id="task-a/job")
    with pytest.raises(FrameworkError) as caught:
        jobs.submit(task, spec)
    assert caught.value.code == "resource_wait"
    jobs.ledger.not_sent.assert_called_once()
    assert jobs.backend.launch_count() == 0
