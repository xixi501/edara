"""Persistent fake backend: no network, real time sleeps or in-memory jobs."""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
from threading import Barrier

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import AdmissionWait, ExperimentSpec
from edara.framework.experiments.fake import BackendFull, FakeBackend


def spec(**updates):
    return ExperimentSpec(experiment_id="experiment-a", run_id="run-a", task_id="task-a",
                          dependencies=(), **updates)


def test_reopen_and_collect_preserves_result_and_launch_identity(tmp_path):
    path = tmp_path / "jobs.sqlite"
    first = FakeBackend(path, clock=lambda: 100).submit("task-a/job", spec())
    assert first.status == "running"
    backend = FakeBackend(path, clock=lambda: 120)
    assert backend.submit("task-a/job", spec()) == first
    with pytest.raises(AdmissionWait) as waiting:
        backend.collect(first.job_id)
    assert waiting.value.retry_at == 160
    backend = FakeBackend(path, clock=lambda: 160)
    result = backend.collect(first.job_id)
    assert result.status == "succeeded"
    assert result.backend == "fake"
    assert result.cost_microusd == 20
    assert result.result["simulation"] is True
    assert result.result["scientific_acceptance"] is False
    assert backend.collect(first.job_id) == result
    assert FakeBackend(path, clock=lambda: 0).status(first.job_id) == result
    assert backend.submit("task-a/job", spec()) == result
    assert backend.launch_count() == 1


def test_same_key_changed_spec_is_rejected_without_launch(tmp_path):
    backend = FakeBackend(tmp_path / "jobs.sqlite", clock=lambda: 100)
    first = backend.submit("task-a/job", spec())
    with pytest.raises(FrameworkError) as caught:
        backend.submit("task-a/job", spec(payload="different input"))
    assert caught.value.code == "identity_conflict"
    assert backend.lookup("task-a/job") == first
    assert backend.lookup("not-created") is None
    assert backend.launch_count() == 1


@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
def test_completion_wins_cancel_race_and_remains_metered(tmp_path, outcome):
    path = tmp_path / "jobs.sqlite"
    first = FakeBackend(path, clock=lambda: 0).submit("task-a/job", spec(outcome=outcome))
    backend = FakeBackend(path, clock=lambda: 60)
    result = backend.cancel(first.job_id)
    assert result.status == outcome
    assert result.cost_microusd == 20
    assert backend.collect(first.job_id) == result
    assert backend.cancel(first.job_id) == result


def test_cancel_wins_before_ready_and_cost_is_not_discarded(tmp_path):
    path = tmp_path / "jobs.sqlite"
    backend = FakeBackend(path, clock=lambda: 0)
    first = backend.submit("task-a/job", spec())
    cancelled = backend.cancel(first.job_id)
    assert cancelled.status == "cancelled"
    assert cancelled.cost_microusd == 20
    assert cancelled.result["scientific_acceptance"] is False
    assert FakeBackend(path, clock=lambda: 1000).collect(first.job_id) == cancelled
    second = backend.submit("task-b/job", spec())
    assert second.status == "running"
    assert backend.launch_count() == 2


def test_capacity_persists_and_full_submission_definitely_did_not_start(tmp_path):
    path = tmp_path / "jobs.sqlite"
    first = FakeBackend(path, clock=lambda: 0).submit("task-a/job", spec())
    backend = FakeBackend(path, clock=lambda: 30)
    with pytest.raises(BackendFull):
        backend.submit("task-b/job", spec())
    assert backend.lookup("task-b/job") is None
    assert backend.launch_count() == 1
    with pytest.raises(FrameworkError, match="capacity"):
        FakeBackend(path, capacity=2)
    reopened = FakeBackend(path, clock=lambda: 60)
    assert reopened.submit("task-b/job", spec()).status == "running"
    assert reopened.status(first.job_id).status == "succeeded"
    assert reopened.launch_count() == 2


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_connections_cannot_bypass_uniqueness_or_capacity(tmp_path, same_key):
    path = tmp_path / "jobs.sqlite"
    backends = [FakeBackend(path, clock=lambda: 0), FakeBackend(path, clock=lambda: 0)]
    barrier = Barrier(2)

    def submit(index):
        barrier.wait(timeout=10)
        try:
            return backends[index].submit("task-a/job" if same_key else f"task-{index}/job", spec())
        except BackendFull:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        observations = list(executor.map(submit, (0, 1)))
    assert backends[0].launch_count() == 1
    if same_key:
        assert observations[0] == observations[1]
    else:
        assert sum(value is not None for value in observations) == 1


def test_job_survives_real_process_exit_without_local_receipt(tmp_path):
    path = tmp_path / "jobs.sqlite"
    child = """
import json, os, sys
from pathlib import Path
from edara.framework.domain.workspace import ExperimentSpec
from edara.framework.experiments.fake import FakeBackend
backend = FakeBackend(Path(sys.argv[1]), clock=lambda: 100)
backend.submit('task-a/job', ExperimentSpec.model_validate(json.loads(sys.argv[2])))
os._exit(31)
"""
    result = subprocess.run([sys.executable, "-c", child, str(path), json.dumps(spec().model_dump(mode="json"))],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 31, result.stderr
    backend = FakeBackend(path, clock=lambda: 200)
    recovered = backend.submit("task-a/job", spec())
    assert recovered.status == "succeeded"
    assert backend.collect(recovered.job_id) == recovered
    assert backend.launch_count() == 1


def test_unknown_job_has_no_side_effect(tmp_path):
    backend = FakeBackend(tmp_path / "jobs.sqlite")
    with pytest.raises(FrameworkError) as caught:
        backend.cancel("unknown")
    assert caught.value.code == "unknown_job"
    assert backend.launch_count() == 0
