"""Cross-module memory contracts through the existing control graph."""
import asyncio

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.memory import MEMORY_CONTRACT
from edara.framework.profiles.literature import profile
from edara.framework.providers.science_fake import ScienceFakeModel
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.science_repository import create_science_run
from edara.framework.storage.workspace import Workspace


def test_science_memory_stale_round_is_consumed_then_reobserved(tmp_path, monkeypatch):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("memory", 100000)
    workspace.configure_account("fake")
    settings = profile("literature_supported")
    settings["memory_contract"] = MEMORY_CONTRACT
    repo = create_science_run(workspace, "literature_supported", "memory", settings=settings)
    calls = AsyncCalls(repo)
    generate = ScienceFakeModel._generate
    sent = []

    def arriving_event(model, messages, stop=None, run_manager=None, **kwargs):
        result = generate(model, messages, stop=stop, run_manager=run_manager, **kwargs)
        sent.append(result)
        if len(sent) == 1:
            # A normal concurrent event changes the snapshot, not its identity.
            # No scientific receipt or verdict is fabricated by this fixture.
            with repo.workspace.transaction() as db:
                repo._event(db, repo.root_task().task_id, "control", "concurrent-control-event")
        return result

    monkeypatch.setattr(ScienceFakeModel, "_generate", arriving_event)

    async def turn(round_index=None):
        async def no_hook(*_):
            pass
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, calls, saver, no_hook)
            return await graph.ainvoke(None if round_index is None else {"round_index": round_index},
                {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")

    first = asyncio.run(turn(0))["decision"]
    assert first["admission_status"] == "stale" and first["task_ids"] == []
    assert len(repo.tasks()) == 1
    second = asyncio.run(turn(1))["decision"]
    assert second["admission_status"] == "admitted" and len(second["task_ids"]) == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
        consumed = [tuple(r) for r in db.execute("SELECT operation_id,owner_id FROM consumption WHERE run_id=?", (repo.run_id,))]
        assert len(consumed) == 2 and {r[1] for r in consumed} == {first["decision_id"], second["decision_id"]}
    assert calls.ledger.summary()["spent_microusd"] == 40
    assert len(sent) == 2 and all(row["send_count"] == 1 for row in calls.rows())
    before = calls.rows()
    assert asyncio.run(turn())["decision"] == second
    assert calls.rows() == before and len(sent) == 2
