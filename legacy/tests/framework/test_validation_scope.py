"""The explicit new scientific start keeps native accounting and scoped evidence."""
import asyncio
from copy import deepcopy
import json

import httpx
import pytest
from langchain_core.messages import HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.scientific_validation import expected_scope, state, require_search
from edara.framework.storage.scientific_coverage import search_catalog
from edara.framework.storage import research_memory, live_repository
from test_continuation_later_stages import later_stage
from test_materials_only_validation import validation_inputs
from test_scientific_continuation import planned, successor, switch, facts
from test_live_profile import PARSER


def fresh_scope(tmp_path, monkeypatch, *, memory=False):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    origin = fixture.repo
    if memory:
        fixture.config = fixture.config.model_copy(update={"memory_contract": "edara.research-memory/v1"})
    inputs = validation_inputs(fixture, inputs)
    child = successor(fixture, planned(fixture, inputs))
    switch(fixture, child)
    return fixture, origin


def original_facts_unchanged(origin, before):
    after = facts(origin)
    previous_work = before["source_work"]
    assert all(row in after["source_work"] for row in previous_work)
    assert {key: value for key, value in after.items() if key != "source_work"} == {
        key: value for key, value in before.items() if key != "source_work"}


def test_initial_pdfs_and_old_search_do_not_skip_scoped_search(tmp_path, monkeypatch):
    fixture, origin = fresh_scope(tmp_path, monkeypatch)
    repo = fixture.repo
    before = facts(origin)
    with repo.workspace.connection() as db:
        assert search_catalog(origin, db, "method")["searches"]
        assert repo._target_documents(db, "method")
        assert search_catalog(repo, db, "method")["searches"] == []
        with pytest.raises(FrameworkError, match="search first"):
            require_search(repo, db)
    view = repo.observe().research[0]
    assert not view["scientific_validation"]["search_completed"]
    actions = repo.legal_actions(repo.observe())
    assert {a["work_kind"] for a in actions if a["action"] == "dispatch"} == {"acquire"}
    acquire = next(a for a in actions if a.get("work_kind") == "acquire")
    assert acquire["acquisition_scope"]["methods"] == ["external_search"]
    assert acquire["acquisition_scope"]["gap_ids"] == [view["scientific_validation"]["exploration_gap_id"]]
    task = fixture.dispatch("acquire")
    result = fixture.execute(task)
    assert repo.receipt(task.task_id).status == "recorded", result
    with repo.workspace.connection() as db:
        current = state(repo, db)
        catalog = search_catalog(repo, db, "method")
        assert current["search_completed"]
        assert {fact["run_id"] for fact in catalog["searches"]} == {repo.run_id}
        assert all(fact["status"] == "ok" for fact in catalog["searches"])
        for fact in catalog["searches"]:
            row = db.execute("SELECT * FROM operations WHERE operation_id=?", (fact["operation_id"],)).fetchone()
            assert row["phase"] == "received" and row["cost"] is not None and row["hold"] == 0
            assert db.execute("SELECT 1 FROM consumption WHERE operation_id=?", (fact["operation_id"],)).fetchone()
    assert not repo.inspect("selection")
    assert not [x for x in repo.inspect("proposal") if x["kind"] == "assessment"]
    assert any(a.get("work_kind") == "extract" for a in repo.legal_actions(repo.observe()))
    rows, budget, sends = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(task)
    assert fixture.calls.rows() == rows and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sends
    original_facts_unchanged(origin, before)


@pytest.mark.parametrize("phase", ["outcome_unknown", "received_unsettled", "not_sent"])
def test_unconfirmed_search_never_satisfies_new_validation(tmp_path, monkeypatch, phase):
    fixture, _ = fresh_scope(tmp_path, monkeypatch)
    task = fixture.dispatch("acquire")
    fixture.execute(task)
    with fixture.repo.workspace.transaction() as db:
        identities = [row[0] for row in db.execute("SELECT operation_id FROM searches WHERE run_id=?", (fixture.repo.run_id,))]
        assert identities
        for identity in identities:
            db.execute("UPDATE operations SET phase=? WHERE operation_id=?", (phase, identity))
    # These isolated negative ledger snapshots must never authorize a send or
    # treat the retained response as a settled search result.
    before, budget, sends = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    with fixture.repo.workspace.connection() as db:
        assert not state(fixture.repo, db)["search_completed"]
        with pytest.raises(FrameworkError):
            require_search(fixture.repo, db)
    assert fixture.calls.rows() == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sends


def test_materials_mode_rejects_direct_create_and_scope_tampering(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    inputs = validation_inputs(fixture, inputs)
    before, budget = facts(fixture.repo), fixture.calls.ledger.summary()
    with pytest.raises(FrameworkError, match="sealed native predecessor"):
        live_repository.create_live_run(fixture.repo.workspace, "shared-campaign", fixture.config, PARSER)
    altered = deepcopy(inputs)
    altered["target_config"]["scientific_validation"]["validation_scope"] = "scientific-validation:" + "0" * 64
    with pytest.raises(FrameworkError, match="original problem or material"):
        planned(fixture, altered)
    with fixture.repo.workspace.connection() as db:
        assert expected_scope(fixture.repo, db, fixture.repo.run_id) == fixture.config.scientific_validation.validation_scope
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert facts(fixture.repo) == before and fixture.calls.ledger.summary() == budget


@pytest.mark.parametrize("status", ["empty", "failed"])
def test_empty_is_only_execution_floor_and_failed_search_is_not_a_proof(tmp_path, monkeypatch, status):
    client = httpx.AsyncClient
    fixture, origin = fresh_scope(tmp_path, monkeypatch)
    def reply(request):
        assert request.url.host == "export.arxiv.org"
        fixture.clock.advance()
        body = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>' if status == "empty" else b'not-an-arxiv-feed'
        return httpx.Response(200, stream=httpx.ByteStream(body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**{**kwargs, "transport": httpx.MockTransport(reply)}))
    task = fixture.dispatch("acquire")
    fixture.execute(task)
    with fixture.repo.workspace.connection() as db:
        records = [json.loads(row[0]) for row in db.execute("SELECT data FROM searches WHERE run_id=?", (fixture.repo.run_id,))]
        assert records and {record["status"] for record in records} == {status}
        current = state(fixture.repo, db)
        assert current["search_completed"] is (status == "empty")
        assert all(proof["run_id"] != origin.run_id for proof in current["search_proofs"])
    assert not fixture.repo.inspect("selection")
    assert not [record for record in fixture.repo.inspect("proposal") if record["kind"] in {"candidate", "assessment", "manifest"}]
    assert any(gap["status"] == "open" for gap in fixture.repo.inspect("gap"))


def test_old_generated_memory_is_hidden_even_with_cached_index_and_forged_grant(tmp_path, monkeypatch):
    fixture, origin = fresh_scope(tmp_path, monkeypatch, memory=True)
    repo, task = fixture.repo, fixture.repo.root_task()
    old_entries = research_memory._entries(origin)
    assert any(entry["reference"]["table"] == "science_artifacts" for entry in old_entries)
    async def retained_index():
        async with research_memory._store(repo) as store:
            for entry in old_entries:
                await store.aput(research_memory._namespace(repo, "entries"), entry["memory_id"], entry, index=False)
    asyncio.run(retained_index())
    before, budget, sends = facts(origin), fixture.calls.ledger.summary(), len(fixture.sent)
    directory = asyncio.run(research_memory.search_memory(repo, task))
    assert all(item["reference"]["run_id"] == repo.run_id for item in directory["results"])
    assert all(item["reference"]["table"] != "science_artifacts" for item in directory["results"])
    old = next(entry for entry in old_entries if entry["reference"]["table"] == "science_artifacts")
    research_memory._save(repo, research_memory._key("grant", task, old["memory_id"]), old["reference"])
    for read in (research_memory.read_memory,):
        with pytest.raises(FrameworkError) as rejected:
            asyncio.run(read(repo, task, old["memory_id"]))
        assert rejected.value.code == "unauthorized"
    with pytest.raises(FrameworkError) as rejected:
        asyncio.run(research_memory.summarize_memory(repo, task, fixture.calls, old["memory_id"]))
    assert rejected.value.code == "unauthorized"
    assert facts(origin) == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sends


def test_reviewer_128k_is_actual_recorded_wire_not_only_profile_label(tmp_path, monkeypatch):
    from test_maximum_live_capacity import maximum_workspace
    from test_live_execution import install_sender
    from edara.framework.context.recorded import ScienceRecordedModel
    from edara.framework.providers.model_factory import backend_for
    from edara.framework.storage.run_repository import RunRepository
    from edara.framework.storage.workspace import dump
    repo, config, _ = maximum_workspace(tmp_path, monkeypatch, output=131072)
    task = repo.root_task().model_copy(update={"task_id": repo.run_id + ":review-capacity", "role": "reviewer", "work_kind": "review"})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
    authority = RunRepository(repo.workspace, repo.run_id)
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    calls = AsyncCalls(authority)
    model = ScienceRecordedModel(task=task, calls=calls, backend=backend_for(authority, task),
        operation_prefix="worker", operation_id="worker/0", input_limit=1, output_limit=32768)
    asyncio.run(model.ainvoke([HumanMessage(content="Full authorized review input.")]))
    assert config.models["reviewer"].max_output_tokens == 131072
    assert sent[0].body["max_tokens"] == sent[0].output_limit == 131072
    assert len(sent) == 1
    assert calls.rows()[0]["send_count"] == 1
