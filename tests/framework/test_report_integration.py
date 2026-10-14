"""Reports are real independent tasks over the existing scientific control graph."""
import asyncio
import pytest
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace


@pytest.mark.parametrize("profile", ["report_stopped", "report_proposal"])
def test_report_author_and_reviewer_finish_and_resume_without_new_calls(tmp_path, profile):
    workspace = Workspace.create(tmp_path / profile)
    workspace.create_campaign("report", 100000)
    workspace.configure_account("fake")
    repo = workspace.create_run(profile, "report")
    calls = AsyncCalls(repo)
    result = asyncio.run(run(repo, calls))
    assert not result["failures"], result["failures"]
    assert result["observation"]["stopped"]
    reports, reviews = repo.inspect("report"), repo.inspect("report_review")
    assert reports and reviews
    assert reports[-1]['claims'] and reports[-1]['bindings']
    assert all(c['claim_id'].startswith('claim-') and c['report_id']==reports[-1]['artifact_id'] for c in reports[-1]['claims'])
    assert {b['claim_id'] for b in reports[-1]['bindings']} == {c['claim_id'] for c in reports[-1]['claims']}
    assert reports[-1]["task_id"] != reviews[-1]["task_id"]
    assert reviews[-1]["draft"]["review"]["verdict"] == "accepted"
    snapshot = repo.inspect("report_snapshot")[-1]
    assert any(d["kind"] == "not_run" for d in snapshot["disclosures"])
    if profile == "report_stopped":
        assert any(d["kind"] == "stopped" for d in snapshot["disclosures"])
    else:
        assert any(b["kind"] == "span" for b in snapshot["basis"])
    before = [(r["operation_id"], r["send_count"], r["cost_microusd"]) for r in calls.rows()]
    asyncio.run(run(workspace.run(repo.run_id), calls, resume=True))
    assert before == [(r["operation_id"], r["send_count"], r["cost_microusd"]) for r in calls.rows()]
    assert reports == repo.inspect("report") and reviews == repo.inspect("report_review")
