"""Real offline supplementary research changes only dependent proposal branches."""
from __future__ import annotations

import asyncio
import pytest

from edara.framework.domain.workspace import AccountLimits
from edara.framework.profiles.proposal import profile
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace


@pytest.mark.parametrize("review_loop", [False, True])
def test_reviewed_new_paper_invalidates_selected_branch_and_preserves_other_candidate(tmp_path, review_loop, monkeypatch):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("backtracking", 100000)
    workspace.configure_account("fake", AccountLimits())
    if review_loop:
        from edara.framework.storage.proposal_repository import create_proposal_run
        from edara.framework.storage.review_corrections import VERSION
        repo = create_proposal_run(workspace, "proposal_backtracking", "backtracking",
            settings={**profile("proposal_backtracking"), "review_loop_contract":VERSION})
        # The new menu also permits work on the rejected alternative. This
        # fixture Policy completes its valid selection before optional work.
        from edara.framework.providers.proposal_fake import ProposalFakeModel
        original_policy = ProposalFakeModel._decision
        def selected_work(payload):
            if any(v.get("proposal", {}).get("selection") for v in payload["observation"]["research"]):
                for action in payload["legal_actions"]:
                    if any(a["work_kind"] in {"method", "plan", "review_proposal"} for a in action.get("assignments", ())):
                        return {**action, "reason":"Complete the current selected design while preserving the rejected alternative."}
            return original_policy(payload)
        monkeypatch.setattr(ProposalFakeModel, "_decision", staticmethod(selected_work))
    else:
        repo = workspace.create_run("proposal_backtracking", "backtracking")
    # This full evidence-return scenario now includes independent challenges.
    # Grant sufficient fixture Policy work before any operation is prepared;
    # production/live authorizations and cumulative money limits are unchanged.
    root = repo.root_task()
    root = root.model_copy(update={"resources": root.resources.model_copy(update={"max_model_calls": 64})})
    with workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (root.model_dump_json(), repo.run_id, root.task_id))
        db.execute("UPDATE scopes SET call_limit=64 WHERE scope_id=?", (root.budget_scope_id,))
    calls = AsyncCalls(repo)
    before = {}
    trace = []

    async def witness(boundary, task_id):
        if boundary != "after_science_commit":
            return
        task = repo.task(task_id)
        trace.append(task.work_kind)
        proposal = repo.observe().research[0]["proposal"]
        records = proposal["artifacts"]
        if task.work_kind == "review_proposal" and not before:
            review = next((record for record in records if record["kind"] == "proposal_review"
                           and record.get("current", True)), None)
            if review and any(f.get("required_action") == "supplement" for f in review["data"]["findings"]):
                before.update({"records": records, "selection": proposal["selection"],
                               "subjects": proposal["subjects"], "review": review,
                               "sources": repo.inspect("source")})

    result = asyncio.run(run(repo, calls, hooks=witness))
    assert before, (result.get("failures"), trace)
    assert repo.observe().stopped
    assert not repo.observe().blocked_task_ids, result.get("failures")
    current = repo.observe().research[0]["proposal"]
    records = current["artifacts"]
    initial_candidates = [r for r in before["records"] if r["kind"] == "candidate"]
    initial_a = next(r for r in initial_candidates if "adaptive selection" in r["data"]["mechanism"].lower())
    initial_b = next(r for r in initial_candidates if "independent-sample analysis" in r["data"]["mechanism"].lower())
    assert before["selection"]["data"]["candidate_id"] == initial_a["artifact_id"]
    assert current["selection"]["data"]["candidate_id"] == initial_b["artifact_id"]
    assert current["manifest"]["status"] == "accepted"
    assert current["manifest"]["experiment_status"] == "not_run"
    initial_b_check = next(r for r in before["records"] if r["kind"] == "assessment"
                           and r["data"]["candidate_id"] == initial_b["artifact_id"])
    final_b_check = next(r for r in records if r["artifact_id"] == initial_b_check["artifact_id"])
    assert final_b_check["current"]
    assert final_b_check["data"] == initial_b_check["data"]
    assert next(r for r in records if r["artifact_id"] == initial_b["artifact_id"])["data"] == initial_b["data"]
    final_a_check = next(r for r in records if r["kind"] == "assessment" and r["current"]
                         and r["data"]["candidate_id"] == initial_a["artifact_id"])
    assert any(c["judgment"] == "contradicted" for c in final_a_check["data"]["conditions"])
    assert "independent_replication_missing" in final_a_check["data"]["resolved_finding_keys"]
    invalidations = repo.inspect("invalidation")
    invalidated = {r["artifact_id"] for r in invalidations}
    expected = {r["artifact_id"] for r in before["records"] if r["kind"] in
                {"comparison", "selection", "method", "plan", "proposal_review", "manifest"}}
    assert expected <= invalidated
    assert initial_b["artifact_id"] not in invalidated
    assert initial_b_check["artifact_id"] not in invalidated
    assert len(repo.inspect("source")) == 3
    assert all(source in repo.inspect("source") for source in before["sources"])
    supplement = next(task for task in repo.tasks() if task.work_kind == "acquire"
                      and repo.package(task).query_terms == tuple(profile("proposal_backtracking")["supplement_query_terms"]))
    package = repo.package(supplement)
    assert any(before["review"]["artifact_id"] in str(value) for value in package.model_dump().values())
    assert any("independent replication" in gap.description.lower() for gap in package.gaps)
    assert any("independent replication" in gap["description"].lower() and gap["status"] == "open"
               for gap in repo.inspect("gap"))  # Material arrival did not close the scientific gap.
    assert trace.count("acquire") == 2
    assert trace.index("review_proposal") < max(i for i, kind in enumerate(trace) if kind == "acquire")
    sources = {row["artifact_id"]: row for row in repo.inspect("artifact")}
    counter_ids = {relation["artifact_id"] for relation in repo.observe().research[0]["accepted_relations"]
                   if relation["relation"] == "contradicts"}
    assert counter_ids
    reviewed_ids = {review["artifact_id"] for review in repo.inspect("review") if review["verdict"] == "accepted"}
    assert counter_ids <= reviewed_ids
    assert all(sources[identity]["task_id"] != review["task_id"] for identity in counter_ids
               for review in repo.inspect("review") if review["artifact_id"] == identity)
    sent = calls.rows()
    assert all(row["send_count"] == 1 for row in sent)
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == sent
