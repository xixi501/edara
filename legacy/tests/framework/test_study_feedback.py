"""Original quota inheritance and actual exploratory recomputation through graphs."""
import json
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.experiments.study_service import StudyJobService
from test_study_integration import make_study, finish


def test_two_repairs_stop_at_third_independent_rejection(tmp_path):
    repo = make_study(tmp_path, "study_two_repairs")
    jobs = StudyJobService(repo)
    try:
        result = finish(repo, AsyncCalls(repo), jobs)
        assert not result.get("failures"), result.get("failures")
        assert result["observation"]["stopped"]
        assert len(repo.inspect("repair")) == 2
        reviews = [a for a in repo.inspect("proposal") if a["kind"] == "implementation_review"]
        assert len(reviews) == 3
        assert all(a["data"]["verdict"] == "rejected" for a in reviews)
        assert not repo.inspect("commitment")
        assert not repo.inspect("study_job")
    finally:
        if jobs.backend: jobs.backend.close()


def test_technical_repair_preserves_failed_code_and_scientific_quota(tmp_path):
    repo = make_study(tmp_path, "study_implementation_error")
    calls, jobs = AsyncCalls(repo), StudyJobService(repo)
    try:
        result = finish(repo, calls, jobs)
        assert not result.get("failures"), result.get("failures")
        assert result["observation"]["stopped"]
        assert len(repo.inspect("repair")) == 1
        assert len(repo.inspect("implementation")) == 2
        assert not repo.inspect("revision")
        assert len(repo.inspect("result")) == 1
        assert repo.inspect("result")[0]["data"]["execution_status"] == "succeeded"
    finally:
        if jobs.backend: jobs.backend.close()


def test_exploratory_definition_is_actually_recomputed_on_original_raw_data(tmp_path):
    repo = make_study(tmp_path, "study_exploratory")
    calls, jobs = AsyncCalls(repo), StudyJobService(repo)
    try:
        result = finish(repo, calls, jobs)
        assert not result.get("failures"), result.get("failures")
        assert result["observation"]["stopped"]
        exploratory = [a for a in repo.inspect("proposal") if a["kind"] == "result_informed_analysis"]
        assert len(exploratory) == 1
        changed = exploratory[0]["data"]
        assert changed["spec"]["meaningful_effect"] == 0.2
        assert changed["result_id"] in changed["exposed_result_ids"]
        assert changed["spec_id"] != changed["original_spec_id"]
        with repo.workspace.connection() as db:
            analyses = repo.inspect("analysis")
            bindings = {a["artifact_id"]: repo._analysis_spec_binding(db, a["artifact_id"]) for a in analyses}
        assert changed["spec_id"] in bindings.values()
        assert changed["original_spec_id"] in bindings.values()
        first = repo.inspect("result")[0]
        assert first["artifact_id"] == changed["result_id"]
        assert repo.inspect("result_review")[0]["data"]["scientific_observation"] == "negative"
        commitments = [json.loads(r["data"]) for r in repo.inspect("commitment")]
        assert len({c["resource_ids"][0] for c in commitments}) == len(commitments)
    finally:
        if jobs.backend: jobs.backend.close()
