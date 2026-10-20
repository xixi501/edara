"""Source tools use real scientific transactions and the recorded call ledger."""
import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage
import pytest

from edara.framework.domain.contracts import FrameworkError, InjectedCrash
from edara.framework.domain.workspace import AccountLimits, DecisionDraft
from edara.framework.literature import LiteratureService, FixtureParser, FixtureTransport
from edara.framework.profiles.literature import profile, QUERY
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace


async def authorize(tmp_path, name="literature_supported"):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("science", 10000)
    workspace.configure_account("fake", AccountLimits())
    repo = workspace.create_run(name, "science")
    calls = AsyncCalls(repo)
    observation = repo.observe()
    draft = DecisionDraft(action="dispatch", role="evidence", work_kind="acquire", targets=("method",), reason="Read evidence for the explicit applicability gap")
    operation_id = repo.root_task().task_id + "/policy/0"
    message = HumanMessage(content=json.dumps({"role": "policy", "goal": repo.root_task().goal,
        "round_index": 0, "observation": observation.model_dump(mode="json"), "legal_actions": repo.legal_actions(observation)}, sort_keys=True))
    async def send():
        return AIMessage(content=draft.model_dump_json(), response_metadata={"simulation_cost_microusd": 20})
    await calls.invoke(operation_id, repo.root_task(), [message], [], send)
    decision = repo.decide(0, draft, observation, operation_id)
    task = repo.task(decision.task_ids[0])
    fixtures = profile(name)["fixtures"]
    transport = FixtureTransport(fixtures["searches"], fixtures["documents"])
    parser = FixtureParser(fixtures["parsed_documents"])
    return repo, task, calls, transport, parser


def test_response_saved_recovery_and_exact_read_delivery(tmp_path):
    async def scenario():
        repo, task, calls, transport, parser = await authorize(tmp_path)
        search_id = task.task_id + "/search"
        fetch_id = task.task_id + "/fetch"
        async def fault(boundary, operation_id):
            if boundary == "after_response_saved":
                raise InjectedCrash("Response captured before next scientific write")
        crashing = LiteratureService(repo, AsyncCalls(repo, fault=fault), transport, parser)
        service = LiteratureService(repo, calls, transport, parser)
        with pytest.raises(InjectedCrash):
            await crashing.search(task, search_id, "crossref", QUERY)
        saved_raw = next(row["response"]["payload"] for row in calls.rows() if row["operation_id"] == search_id)
        assert "raw" in saved_raw and "candidates" not in saved_raw
        result = await service.search(task, search_id, "crossref", QUERY)
        assert await service.search(task, search_id, "crossref", QUERY) == result
        assert transport.search_count == 1 and len(repo.searches(task)) == 1
        with pytest.raises(InjectedCrash):
            await crashing.acquire(task, fetch_id, result["search_id"], 0)
        acquired = await service.acquire(task, fetch_id, result["search_id"], 0)
        assert await service.acquire(task, fetch_id, result["search_id"], 0) == acquired
        assert transport.fetch_count == 1 and len(repo.documents(task)) == 1
        assert repo.science_reads(task.task_id) == ()
        directory = await service.locate(task, "condition C")
        assert directory["spans"] and all("text" not in item for item in directory["spans"])
        assert repo.science_reads(task.task_id) == ()
        read = service.read_span(task, directory["spans"][0]["span_id"])
        assert read["text"] and repo.science_reads(task.task_id)
        assert all(row["send_count"] == 1 for row in calls.rows())
        assert repo.inspect("gap")[0]["status"] == "open"
    asyncio.run(scenario())


def test_malformed_search_is_saved_before_normalization(tmp_path):
    async def scenario():
        repo, task, calls, transport, parser = await authorize(tmp_path)
        transport.searches[("crossref", QUERY)] = {"message": None}
        service = LiteratureService(repo, calls, transport, parser)
        result = await service.search(task, task.task_id + "/invalid", "crossref", QUERY)
        assert result["status"] == "failed" and result["candidates"] == []
        raw = next(row for row in calls.rows() if row["kind"] == "search")
        assert raw["response"]["payload"]["raw"] == {"message": None}
        assert raw["response"]["simulation_cost_microusd"] == 20
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["fetch", "parse"])
def test_received_failure_remains_recorded_and_is_not_a_scientific_rejection(tmp_path, failure):
    async def scenario():
        name = "literature_fetch_failure" if failure == "fetch" else "literature_supported"
        repo, task, calls, transport, parser = await authorize(tmp_path, name)
        if failure == "parse":
            parser = FixtureParser({})
        service = LiteratureService(repo, calls, transport, parser)
        search = await service.search(task, task.task_id + "/search", "crossref", QUERY)
        result = await service.acquire(task, task.task_id + "/fetch", search["search_id"], 0)
        assert result["status"] == failure + "_failed"
        assert repo.documents(task) == ()
        assert repo.inspect("artifact") == [] and repo.inspect("review") == []
        fetch = next(row for row in calls.rows() if row["kind"] == "fetch")
        assert fetch["phase"] == "received" and fetch["send_count"] == 1
        assert fetch["response"]["simulation_cost_microusd"] == 20
    asyncio.run(scenario())


def test_bad_scope_is_rejected_before_any_transport_send(tmp_path):
    async def scenario():
        repo, task, calls, transport, parser = await authorize(tmp_path)
        service = LiteratureService(repo, calls, transport, parser)
        with pytest.raises(FrameworkError):
            await service.search(task, task.task_id + "/bad-provider", "arxiv", QUERY)
        with pytest.raises(FrameworkError):
            await service.search(task, task.task_id + "/bad-query", "crossref", "an unrelated topic")
        with pytest.raises(FrameworkError):
            await service.acquire(task, task.task_id + "/bad-source", "another-run-search", 0)
        assert transport.search_count == transport.fetch_count == 0
        assert len(calls.rows()) == 1
    asyncio.run(scenario())
