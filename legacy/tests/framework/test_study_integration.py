"""Real CPU results through independent graphs, the shared ledger and scientific feedback."""
from __future__ import annotations
import asyncio
import json
import os
from pathlib import Path
import pytest
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.experiments.study_service import StudyJobService
from edara.framework.runtime.host import run


def make_study(tmp_path, profile):
    environment = os.environ.get("EDARA_STUDY_ENVIRONMENT")
    if not environment: pytest.skip("Real Docker acceptance requires an explicitly prepared CPU environment")
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("study", 100000)
    workspace.configure_account("fake")
    workspace.configure_experiment_environment(json.loads(Path(environment).read_bytes()))
    return workspace.create_run(profile, "study")


def finish(repo, calls, jobs, *, resume=False):
    for attempt in range(6):
        result = asyncio.run(run(repo, calls, jobs, resume=resume or attempt > 0))
        if result["observation"]["stopped"] or result.get("failures"): return result
        running = [job for job in repo.inspect("study_job") if json.loads(job["observation"])["status"] == "running"]
        if not running: return result
        for job in running:
            observation = json.loads(job["observation"])
            jobs.backend.client.wait(observation["job_id"], timeout=130)
    raise AssertionError("Study exceeded its bounded number of external completions")


@pytest.mark.parametrize("profile,expected", [("study_supported", "positive"), ("study_boundary", "inconclusive"),
                                             ("study_shift", "negative"), ("study_corrupt", "not_assessable")])
def test_real_study_routes_and_zero_send_resume(tmp_path, profile, expected):
    repo = make_study(tmp_path, profile)
    calls, jobs = AsyncCalls(repo), StudyJobService(repo)
    try:
        output = finish(repo, calls, jobs)
        assert not output.get("failures"), output.get("failures")
        assert output["observation"]["stopped"], output.get("resource_waits")
        reviews = repo.inspect("result_review")
        assert reviews, [(a["kind"], a["data"]) for a in repo.inspect("proposal")[-4:]]
        assert reviews[0]["data"]["scientific_observation"] == expected
        assert all(a["data"]["experiment_status"] == "not_run" for a in repo.inspect("proposal") if a["kind"] == "manifest")
        results = repo.inspect("result")
        assert all(a["data"]["execution_status"] == "succeeded" for a in results)
        assert repo.inspect("verification")[0]["data"]["status"] == ("verified" if profile != "study_corrupt" else "verified")
        if profile == "study_shift":
            assert len(results) == 2
            assert len(repo.inspect("revision")) == 1
            assert reviews[0]["data"]["verdict"] == "accepted"
            commitments = [json.loads(r["data"]) for r in repo.inspect("commitment")]
            assert commitments[0]["resource_ids"] != commitments[1]["resource_ids"]
            assert commitments[0]["candidate_id"] != commitments[1]["candidate_id"]
        before = [(r["operation_id"], r["send_count"], r["cost_microusd"]) for r in calls.rows()]
        previous_results = [r["artifact_id"] for r in results]
        asyncio.run(run(repo, calls, jobs, resume=True))
        assert before == [(r["operation_id"], r["send_count"], r["cost_microusd"]) for r in calls.rows()]
        assert previous_results == [r["artifact_id"] for r in repo.inspect("result")]
    finally:
        if jobs.backend is not None: jobs.backend.close()
