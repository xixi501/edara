"""An application receipt wins over a lagging execution checkpoint."""
import asyncio
from types import SimpleNamespace
from langgraph.checkpoint.memory import InMemorySaver
from edara.framework.domain.workspace import Task, Receipt, ScopedBlob
from edara.framework.runtime.task_graph import task_graph


def test_stale_execution_receipt_cannot_create_a_job_during_graph_recovery():
    task = Task(task_id="task", run_id="run", parent_task_id="policy", target_id="method", goal="study",
        role="experiment", work_kind="execute_experiment", allowed_capabilities=("execute_experiment",),
        materials=(), budget_scope_id="scope", account_id="fake")
    receipt = Receipt(commit_id="commit", run_id="run", task_id="task", target_id="method", status="stale",
        content=ScopedBlob(run_id="run", sha256="0"*64, size_bytes=0), dependencies=(), reason="Changed before dispatch")
    def forbidden(*args): raise AssertionError("A saved stale receipt must prevent new external effects")
    repo = SimpleNamespace(receipt=lambda task_id: receipt)
    jobs = SimpleNamespace(submit=forbidden, status=forbidden, collect=forbidden)
    async def hook(*args): pass
    graph = task_graph(task, repo, None, jobs, InMemorySaver(), hook)
    result = asyncio.run(graph.ainvoke({"task_id": task.task_id}, {"configurable": {"thread_id": "recovery"}}, durability="sync"))
    assert result["receipt"]["status"] == "stale"


def test_two_no_progress_results_stop_before_study_or_literature_dispatch(tmp_path):
    import json
    from edara.framework.storage.workspace import Workspace
    workspace = Workspace.create(tmp_path / "bounded-study")
    workspace.create_campaign("bounded", 10000)
    workspace.configure_account("fake")
    repo = workspace.create_run("study_supported", "bounded")
    assert any(a["action"] == "dispatch" for a in repo.legal_actions(repo.observe()))
    with workspace.transaction() as db:
        goal = repo._goal(db, "method")
        goal["no_progress"] = 2
        db.execute("UPDATE proposal_goals SET data=? WHERE run_id=? AND target_id='method'", (json.dumps(goal), repo.run_id))
    assert repo.legal_actions(repo.observe()) == [{"action": "stop"}]
