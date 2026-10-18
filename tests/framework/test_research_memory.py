"""Native Store index, task grants and recorded summary accounting boundaries."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, messages_to_dict

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.memory import MEMORY_CONTRACT
from edara.framework.profiles.literature import profile
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.research_memory import (
    authorize_summary_request, rebuild_index, search_memory, read_memory, summarize_memory)
from edara.framework.storage.science_repository import create_science_run
from edara.framework.storage.workspace import Workspace, dump


def memory_run(tmp_path, *, enabled=True, goal=None):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("memory", 100000)
    workspace.configure_account("fake")
    settings = profile("literature_supported")
    if goal is not None:
        settings["goal"] = goal
    if enabled:
        settings["memory_contract"] = MEMORY_CONTRACT
    repo = create_science_run(workspace, "literature_supported", "memory", settings=settings)
    return repo


def test_search_exposes_origin_and_prioritizes_actual_research_links(tmp_path):
    from edara.framework.storage.research_progress import install
    old = memory_run(tmp_path, goal="Earlier focusedquestion research")
    old_key = atom(old, "sharedkeyword oldcounterevidence under condition C")
    settings = profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT, "goal": "An unrelatedtopic"}
    other = create_science_run(old.workspace, "literature_supported", "memory", settings=settings)
    other_key = atom(other, "sharedkeyword newer observation under condition C")
    current = create_science_run(old.workspace, "literature_supported", "memory", settings=settings | {"goal": "Current focusedquestion research"})
    current_key = atom(current, "sharedkeyword current observation under condition C")
    with current.workspace.transaction() as db:
        install(db)
        db.execute("INSERT INTO research_lineages VALUES (?,?,?,?,?)", ("research-focused", "memory", "method", "problem-a", "edara.research-progress/v1"))
        db.execute("INSERT INTO research_lineages VALUES (?,?,?,?,?)", ("research-other", "memory", "other-target", "problem-b", "edara.research-progress/v1"))
        for run_id, lineage in ((old.run_id, "research-focused"), (current.run_id, "research-focused"), (other.run_id, "research-other")):
            db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'current',NULL)", (run_id, "method", lineage))
    ranked = search(current, query="sharedkeyword")["results"]
    assert [item["reference"]["object_id"] for item in ranked] == [current_key, old_key, other_key]
    assert ranked[1]["origin_goal"] == "Earlier focusedquestion research"
    assert ranked[1]["campaign_id"] == "memory"
    assert ranked[1]["reference"]["lineage_id"] == "research-focused"
    assert ranked[1]["reference"]["lineage_basis"] == "research_run_binding"
    assert {item["reference"]["object_id"] for item in search(current, query="focusedquestion")["results"]} == {old_key, current_key}
    assert search(current, query="oldcounterevidence")["results"][0]["reference"]["object_id"] == old_key
    assert [item["reference"]["object_id"] for item in search(current)["results"]] == [current_key, old_key, other_key]


def atom(repo, text="Old counterevidence: effect disappears outside condition C", *, kind="atom"):
    """Persist isolated immutable records; these tests confer no Gate acceptance."""
    task = repo.root_task()
    data = {"key": "a", "claim": text, "conditions": ["condition C"]}
    if kind == "relation":
        data.update(target_id="method", question_revision=1)
    with repo.workspace.transaction() as db:
        return repo._put_artifact(db, task, kind, data, ())


def search(repo, task=None, **kwargs):
    return asyncio.run(search_memory(repo, task or repo.root_task(), **kwargs))


def grant(repo, identity):
    return next(x for x in search(repo)["results"] if x["reference"]["object_id"] == identity)["memory_id"]


def test_disabled_memory_creates_no_store(tmp_path):
    repo = memory_run(tmp_path, enabled=False)
    with pytest.raises(FrameworkError, match="not enabled"):
        search(repo)
    assert not (repo.workspace.root / "memory.sqlite").exists()


def test_native_store_rebuild_and_task_bound_read(tmp_path):
    repo = memory_run(tmp_path)
    original = atom(repo)
    result = search(repo, query="counterevidence")
    identity = result["results"][0]["memory_id"]
    assert result["results"][0]["reference"]["object_id"] == original
    assert result["results"][0]["advisory"] is True
    task = repo.root_task()
    read = asyncio.run(read_memory(repo, task, identity))
    assert "counterevidence" in read["content"]["data"]["claim"]
    assert repo.science_reads(task.task_id) == ()
    with pytest.raises(FrameworkError, match="exact memory"):
        asyncio.run(read_memory(repo, task, "memory-forged"))
    # Only the disposable Store is removed; original facts/grants stay intact.
    (repo.workspace.root / "memory.sqlite").unlink()
    assert asyncio.run(rebuild_index(repo))["indexed"] == 1
    assert search(repo)["results"][0]["memory_id"] == identity
    assert asyncio.run(read_memory(repo, task, identity))["content"] == read["content"]


def test_old_accepted_is_rechecked_and_summary_becomes_stale(tmp_path):
    repo = memory_run(tmp_path)
    key = atom(repo, kind="relation")
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO science_reviews VALUES (?,?,?,?,?)", (repo.run_id, "r", key,
            repo.root_task().task_id, dump({"review_id": "r", "verdict": "accepted"})))
    identity = grant(repo, key)
    task, calls = repo.root_task(), AsyncCalls(repo)
    first = asyncio.run(summarize_memory(repo, task, calls, identity))
    assert first["current"] and first["review_status"] == "accepted"
    assert first["summary"]["status"] == "ready"
    with repo.workspace.transaction() as db:
        db.execute("UPDATE questions SET revision=revision+1 WHERE run_id=?", (repo.run_id,))
    later = asyncio.run(read_memory(repo, task, identity))
    assert later["current"] is False
    assert later["review_status"] == "accepted"
    assert later["summary"]["status"] == "stale"
    assert later["evidence_eligibility"] == "requires_current_task_adoption_and_review"


def test_cross_topic_reference_is_advisory_and_requires_new_grant(tmp_path):
    source = memory_run(tmp_path)
    key = atom(source)
    old_id = grant(source, key)
    settings = profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT,
        "question": "An unrelated problem under condition D"}
    repo = create_science_run(source.workspace, "literature_supported", "memory", settings=settings)
    with pytest.raises(FrameworkError, match="exact memory"):
        asyncio.run(read_memory(repo, repo.root_task(), old_id))
    found = search(repo, query="condition C")["results"][0]
    assert found["cross_run"] and found["applicability"] == "not_established_for_current_task"
    read = asyncio.run(read_memory(repo, repo.root_task(), found["memory_id"]))
    assert read["content"]["data"]["conditions"] == ["condition C"]
    assert repo.science_reads(repo.root_task().task_id) == ()


def test_old_source_version_is_read_without_instantiating_old_runtime(tmp_path, monkeypatch):
    source = memory_run(tmp_path)
    key = atom(source)
    with source.workspace.transaction() as db:
        db.execute("UPDATE runs SET source_version='old-frozen-source' WHERE run_id=?", (source.run_id,))
    settings = profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT}
    repo = create_science_run(source.workspace, "literature_supported", "memory", settings=settings)
    original_run = repo.workspace.run

    def only_current(run_id):
        assert run_id != source.run_id, "Old frozen run must not be interpreted by current runtime"
        return original_run(run_id)

    monkeypatch.setattr(repo.workspace, "run", only_current)
    result = search(repo)["results"][0]
    assert result["reference"]["object_id"] == key and result["record_kind"] == "atom"
    assert result["current"] is None and result["current_verification"] == "historical_not_reverified"
    read = asyncio.run(read_memory(repo, repo.root_task(), result["memory_id"]))
    assert read["reference"]["source_version"] == "old-frozen-source"
    assert "condition C" in read["content"]["data"]["conditions"]


def test_committed_proposal_index_preserves_version_and_family(tmp_path):
    from test_proposal_storage import completed
    source, _, _ = completed(tmp_path)
    settings = profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT}
    repo = create_science_run(source.workspace, "literature_supported", "proposal", settings=settings)
    results = search(repo, limit=50)["results"]
    candidate = next(item for item in results if item["record_kind"] == "candidate")
    reference = candidate["reference"]
    with repo.workspace.connection() as db:
        row = db.execute("SELECT family_id,version,kind FROM proposal_artifacts WHERE run_id=? AND artifact_id=?",
                         (source.run_id, reference["object_id"])).fetchone()
    assert reference["family_id"] == row["family_id"] and reference["version"] == row["version"]
    assert reference["lineage_id"] and row["kind"] == candidate["record_kind"]
    assert reference["lineage_basis"] in {"research_run_binding", "task_goal_lineage", "proposal_goal"}
    assert candidate["campaign_id"] == "proposal" and candidate["origin_goal"] == source.root_task().goal
    read = asyncio.run(read_memory(repo, repo.root_task(), candidate["memory_id"]))
    assert read["content"]["family_id"] == reference["family_id"]


def test_exact_content_change_is_rejected_after_grant(tmp_path):
    repo = memory_run(tmp_path)
    key = atom(repo)
    identity = grant(repo, key)
    with repo.workspace.transaction() as db:
        db.execute("UPDATE science_artifacts SET data=json_set(data,'$.data.claim','tampered') "
                   "WHERE run_id=? AND artifact_id=?", (repo.run_id, key))
    with pytest.raises(FrameworkError, match="content changed"):
        asyncio.run(read_memory(repo, repo.root_task(), identity))


def test_blind_and_private_filter_before_matching_and_read(tmp_path):
    repo = memory_run(tmp_path)
    atom(repo, "A source has no reviewer verdict")
    task = repo.root_task()
    with repo.workspace.transaction() as db:
        # Private inputs are never included in the index, even for Policy.
        private = task.model_copy(update={"task_id": task.task_id + ":private", "role": "reviewer",
                                          "work_kind": "external_evaluation"})
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, private.task_id, dump(private)))
        db.execute("INSERT INTO failures VALUES (?,?,?,?)", (repo.run_id, private.task_id, "private", "secret-rubric"))
        db.execute("INSERT INTO failures VALUES (?,?,?,?)", (repo.run_id, task.task_id, "format", "earlier reviewer verdict"))
    public = search(repo)
    assert len(public["results"]) == 2
    assert search(repo, query="secret-rubric")["total"] == 0
    failure_id = next(x["memory_id"] for x in public["results"] if x["kind"] == "engineering")
    # A new challenge gets an independent grant; stale/manually copied IDs fail.
    blind = task.model_copy(update={"task_id": task.task_id + ":challenge", "role": "reviewer",
                                    "challenge_of": "review-hidden"})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, blind.task_id, dump(blind)))
    result = search(repo, blind)
    assert len(result["results"]) == 1
    assert result["results"][0]["review_status"] == "withheld_for_independence"
    assert search(repo, blind, query="earlier")["total"] == 0
    with pytest.raises(FrameworkError):
        asyncio.run(read_memory(repo, blind, failure_id))
    content = asyncio.run(read_memory(repo, blind, result["results"][0]["memory_id"]))
    assert "review_status" not in content["content"] and "review_ids" not in content["content"]


class SummaryBackend:
    _llm_type = "memory-test-summary"

    def __init__(self, response):
        self.response = response
        self.sent = 0

    async def ainvoke(self, messages):
        self.sent += 1
        if isinstance(self.response, BaseException):
            raise self.response
        return AIMessage(content=self.response, response_metadata={"simulation_cost_microusd": 20})


def source_review(repo, artifact_id, review_id, verdict, reason):
    """Original review rows for memory tests, without claiming Gate execution."""
    from edara.framework.domain.science import ReviewRecord
    task = repo.root_task().model_copy(update={"task_id": repo.run_id + ":" + review_id,
        "role": "reviewer", "work_kind": "review", "target_id": "method"})
    review = ReviewRecord(run_id=repo.run_id, review_id=review_id, task_id=task.task_id,
        artifact_id=artifact_id, verdict=verdict, reason=reason, span_ids=("fixture-original-span",), read_set=())
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
        db.execute("INSERT INTO science_reviews VALUES (?,?,?,?,?)", (repo.run_id, review_id, artifact_id, task.task_id, dump(review)))
    return review.model_dump(mode="json")


class ReviewAwareSummary(SummaryBackend):
    def __init__(self):
        super().__init__("")
        self.quoted = []

    async def ainvoke(self, messages):
        record = json.loads(messages[-1].content)["record"]
        self.quoted.append(record)
        self.response = json.dumps({"kind": "working_summary", "notes": "; ".join(
            review["data"]["reason"] for review in record.get("source_reviews", ())) or "Independently inspect the original source conditions."})
        return await super().ainvoke(messages)


@pytest.mark.parametrize("historical_source", [False, True])
def test_old_source_review_objection_remains_searchable_readable_and_summarized(tmp_path, monkeypatch, historical_source):
    from edara.framework.storage.research_memory import _digest
    source = memory_run(tmp_path)
    key = atom(source, "authorvisible source claim under condition C")
    original = source_review(source, key, "review-original", "rejected", "oldcounterfinding: condition C was never measured")
    repo = source
    if historical_source:
        with source.workspace.transaction() as db:
            db.execute("UPDATE runs SET source_version='old-frozen-source' WHERE run_id=?", (source.run_id,))
        repo = create_science_run(source.workspace, "literature_supported", "memory",
            settings=profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT})
    identity = search(repo, query="oldcounterfinding")["results"][0]["memory_id"]
    read = asyncio.run(read_memory(repo, repo.root_task(), identity))
    assert read["source_reviews"][0]["data"] == original
    reference = read["source_reviews"][0]["reference"]
    assert reference["record_sha256"] == _digest(original)
    assert reference["review_id"] == original["review_id"] and reference["task_id"] == original["task_id"]
    assert reference["run_id"] == source.run_id
    if historical_source:
        assert read["current"] is None and read["review_status"] == "historical_not_reverified"
    backend = ReviewAwareSummary()
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls = AsyncCalls(repo)
    first = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert "oldcounterfinding" in first["summary"]["notes"]
    assert first["summary"]["source_review_references"] == [reference]
    source_review(source, key, "review-later", "accepted", "laterassessment: condition C now supported by a narrower reading")
    later = asyncio.run(read_memory(repo, repo.root_task(), identity))
    assert later["summary"]["status"] == "stale"
    assert [r["data"]["review_id"] for r in later["source_reviews"]] == ["review-original", "review-later"]
    assert search(repo, query="oldcounterfinding")["results"][0]["memory_id"] == identity
    second = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert "oldcounterfinding" in second["summary"]["notes"] and "laterassessment" in second["summary"]["notes"]
    assert len(second["summary"]["source_review_references"]) == 2 and backend.sent == 2


def test_blind_source_memory_hides_review_search_read_summary_and_cache(tmp_path, monkeypatch):
    repo = memory_run(tmp_path)
    key = atom(repo, "authorvisible original claim under condition C")
    source_review(repo, key, "review-secret-original", "rejected", "hiddenobjection913: original source contradicted")
    identity = search(repo, query="hiddenobjection913")["results"][0]["memory_id"]
    backend = ReviewAwareSummary()
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls = AsyncCalls(repo)
    ordinary = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert "hiddenobjection913" in ordinary["summary"]["notes"]
    blind = repo.root_task().model_copy(update={"task_id": repo.run_id + ":independent-challenge", "role": "reviewer",
        "work_kind": "review", "target_id": "method", "package_id": "challenge-package", "challenge_of": "review-secret-original"})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, blind.task_id, dump(blind)))
        package = repo._make_package(db, blind, repo._question(db, "method"))
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, package.package_id, blind.task_id, dump(package)))
    assert search(repo, blind, query="hiddenobjection913")["total"] == 0
    assert search(repo, blind, query="authorvisible")["results"][0]["memory_id"] == identity
    read = asyncio.run(read_memory(repo, blind, identity))
    assert "source_reviews" not in read and "hiddenobjection913" not in json.dumps(read)
    independent = asyncio.run(summarize_memory(repo, blind, calls, identity))
    assert backend.sent == 2  # The normal summary cannot be reused by a blind task.
    assert "source_reviews" not in backend.quoted[-1]
    assert independent["summary"]["source_review_references"] == []
    assert "hiddenobjection913" not in json.dumps(independent)
    source_review(repo, key, "review-secret-later", "accepted", "hiddenlater714: unrelated later verdict")
    assert search(repo, blind, query="hiddenlater714")["total"] == 0
    repeated = asyncio.run(summarize_memory(repo, blind, calls, identity))
    assert repeated["summary"] == independent["summary"] and backend.sent == 2


@pytest.mark.parametrize("response", ["not-json", json.dumps({"kind": "working_summary", "notes": "wrong", "references": ["forged"]})])
def test_invalid_summary_cannot_supply_references_and_is_not_resent(tmp_path, monkeypatch, response):
    repo = memory_run(tmp_path)
    identity = grant(repo, atom(repo))
    backend = SummaryBackend(response)
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls = AsyncCalls(repo)
    first = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    second = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert first["summary"]["status"] == "invalid" and "notes" not in first["summary"]
    assert first["summary"] == second["summary"] and backend.sent == 1
    assert calls.rows()[0]["cost_microusd"] == 20


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement"])
def test_summary_interruption_replays_same_response_and_cost(tmp_path, monkeypatch, boundary):
    repo = memory_run(tmp_path)
    identity = grant(repo, atom(repo))
    backend = SummaryBackend('{"kind":"working_summary","notes":"Condition C and old counterevidence remain unresolved"}')
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)

    def fault(point, operation):
        if point == boundary:
            raise RuntimeError("offline injected interruption")

    with pytest.raises(RuntimeError, match="interruption"):
        asyncio.run(summarize_memory(repo, repo.root_task(), AsyncCalls(repo, fault), identity))
    calls = AsyncCalls(repo)
    result = asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert result["summary"]["status"] == "ready" and backend.sent == 1
    assert len(calls.rows()) == 1
    assert calls.rows()[0]["send_count"] == 1 and calls.rows()[0]["cost_microusd"] == 20 and calls.rows()[0]["reserved_microusd"] == 0
    rows = calls.rows()
    asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert calls.rows() == rows


def test_summary_unknown_is_not_resent(tmp_path, monkeypatch):
    repo = memory_run(tmp_path)
    identity = grant(repo, atom(repo))
    backend = SummaryBackend(RuntimeError("unknown transport outcome"))
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError):
        asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    held = calls.rows()[0]["reserved_microusd"]
    with pytest.raises(FrameworkError, match="automatic resend"):
        asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert backend.sent == 1 and held > 0 and calls.rows()[0]["reserved_microusd"] == held


def test_engineering_memory_retains_original_unknown_reservation(tmp_path):
    repo = memory_run(tmp_path)
    task, calls = repo.root_task(), AsyncCalls(repo)

    async def unknown():
        raise RuntimeError("unconfirmed send")

    with pytest.raises(RuntimeError):
        asyncio.run(calls.invoke(task.task_id + "/failed", task, [], [], unknown))
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO failures VALUES (?,?,?,?)", (repo.run_id, task.task_id, "outcome_unknown", "unconfirmed send"))
    before = calls.rows()
    found = search(repo, kind="engineering")["results"][0]
    content = asyncio.run(read_memory(repo, task, found["memory_id"]))["content"]
    operation = content["engineering_context"]["operations"][0]
    assert operation["operation_id"] == before[0]["operation_id"]
    assert operation["reserved_microusd"] == before[0]["reserved_microusd"] > 0
    assert operation["cost_microusd"] is None
    assert content["failure"]["code"] == "outcome_unknown"
    assert calls.rows() == before


def test_engineering_repair_and_successor_references_expire_summary(tmp_path):
    repo = memory_run(tmp_path)
    task, calls = repo.root_task(), AsyncCalls(repo)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO failures VALUES (?,?,?,?)", (repo.run_id, task.task_id, "invalid_model_output", "missing field"))
        binding = {"attempts": [{"operation_id": "original/format-repair", "code": "invalid_model_output", "diagnostic": "still missing"},
                                {"operation_id": "original/format-repair-2", "code": "accepted", "diagnostic": "schema accepted"}]}
        db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)", (repo.run_id, task.task_id, "original/format-repair", "original", dump(binding)))
    found = search(repo, kind="engineering")["results"][0]
    identity = found["memory_id"]
    summary = asyncio.run(summarize_memory(repo, task, calls, identity))
    assert summary["summary"]["status"] == "ready"
    successor = task.model_copy(update={"task_id": task.task_id + ":successor", "correction_of": task.task_id})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, successor.task_id, dump(successor)))
        receipt = {"task_id": successor.task_id, "status": "recorded"}
        db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (repo.run_id, "successor-commit", successor.task_id, "root", "test-receipt", dump(receipt)))
    current = asyncio.run(read_memory(repo, task, identity))
    assert current["summary"]["status"] == "stale"
    engineering = current["content"]["engineering_context"]
    attempts = engineering["format_repair_bindings"][0]["format_attempts"]
    assert [(a["operation_id"], a["code"]) for a in attempts] == [("original/format-repair", "invalid_model_output"), ("original/format-repair-2", "accepted")]
    assert engineering["correction_successors"][0]["receipt"]["commit_id"] == "successor-commit"
    assert engineering["correction_successors"][0]["correction_of"] == task.task_id
    assert current["content"]["failure"]["code"] == "invalid_model_output"


def test_summary_capacity_failure_leaves_no_owner_or_operation(tmp_path):
    repo = memory_run(tmp_path)
    identity = grant(repo, atom(repo))
    with repo.workspace.transaction() as db:
        db.execute("UPDATE questions SET data=json_set(data,'$.input_token_limit',1) WHERE run_id=?", (repo.run_id,))
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as error:
        asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert error.value.code == "context_capacity"
    assert calls.rows() == []
    with repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM metadata WHERE key LIKE 'memory:summary-owner:%'").fetchone()


def test_old_consumer_cannot_start_summary_under_new_source(tmp_path):
    repo = memory_run(tmp_path)
    key = atom(repo)
    with repo.workspace.transaction() as db:
        db.execute("UPDATE runs SET source_version='old-frozen-source' WHERE run_id=?", (repo.run_id,))
    identity = grant(repo, key)
    assert asyncio.run(read_memory(repo, repo.root_task(), identity))["current"] is None
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as error:
        asyncio.run(summarize_memory(repo, repo.root_task(), calls, identity))
    assert error.value.code == "source_version_mismatch"
    assert calls.rows() == []
    with repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM metadata WHERE key LIKE 'memory:summary-owner:%'").fetchone()


@pytest.mark.parametrize("tamper", ["missing_owner", "forged_reference", "forged_content", "wrong_model"])
def test_policy_summary_authorization_requires_exact_owner_and_reference(tmp_path, tamper):
    from copy import deepcopy
    repo = memory_run(tmp_path)
    task = repo.root_task()
    identity = grant(repo, atom(repo))
    requests = []

    class CaptureCalls(AsyncCalls):
        async def invoke(self, operation_id, task, messages, tools, send, **kwargs):
            requests.append({"messages": messages_to_dict(messages), "tools": tools,
                             "model_identity": kwargs["model_identity"]})
            raise RuntimeError("stop before recorded prepare")

    with pytest.raises(RuntimeError, match="before recorded"):
        asyncio.run(summarize_memory(repo, task, CaptureCalls(repo), identity))
    original = requests[0]
    with repo.workspace.connection() as db:
        authorize_summary_request(repo, db, task, original)
    request = deepcopy(original)
    payload = json.loads(request["messages"][1]["data"]["content"])
    if tamper == "missing_owner":
        with repo.workspace.transaction() as db:
            db.execute("DELETE FROM metadata WHERE key=?", ("memory:summary-owner:" + payload["cache_id"],))
    elif tamper == "forged_reference":
        payload["record"]["reference"]["object_id"] = "forged"
    elif tamper == "forged_content":
        payload["record"]["content"]["data"]["claim"] = "Invented supported conclusion"
    else:
        request["model_identity"] = "unfrozen-summary-model"
    request["messages"][1]["data"]["content"] = json.dumps(payload)
    with repo.workspace.connection() as db, pytest.raises(FrameworkError) as error:
        authorize_summary_request(repo, db, task, request)
    assert error.value.code == "unauthorized"
    assert AsyncCalls(repo).rows() == []


def test_live_summary_respects_its_smaller_frozen_output_allowance(tmp_path, monkeypatch):
    import test_live_execution as fixture
    original = fixture.config()
    models = {**original.models, "summary": original.models["summary"].model_copy(
        update={"parameters": {**original.models["summary"].parameters, "max_tokens": 256}})}
    configured = original.model_copy(update={"models": models})
    # Choose unequal role limits before create_live_run freezes the profile.
    monkeypatch.setattr(fixture, "config", lambda: configured)
    repo, frozen, _ = fixture.live_workspace(tmp_path, monkeypatch, memory_contract=MEMORY_CONTRACT)
    assert repo.runtime_settings()["output_token_limit"] > frozen.models["summary"].parameters["max_tokens"]
    found = search(repo)["results"][0]
    sent = fixture.install_sender(monkeypatch,
        ('{"kind":"working_summary","notes":"Keep the original problem conditions explicit"}', "stop", 10))
    calls = AsyncCalls(repo)
    result = asyncio.run(summarize_memory(repo, repo.root_task(), calls, found["memory_id"]))
    assert result["summary"]["status"] == "ready" and len(sent) == 1
    assert sent[0].output_limit == 256 and sent[0].body["max_tokens"] == 256
    row = calls.rows()[0]
    assert row["kind"] == "summary" and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0
    before = calls.rows()
    asyncio.run(summarize_memory(repo, repo.root_task(), calls, found["memory_id"]))
    assert calls.rows() == before and len(sent) == 1


def test_summary_not_sent_explicit_recovery_and_index_rebuild(tmp_path, monkeypatch):
    repo = memory_run(tmp_path)
    identity = grant(repo, atom(repo))
    backend = SummaryBackend(FrameworkError("not_sent", "Known pre-send failure"))
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls, task = AsyncCalls(repo), repo.root_task()
    with pytest.raises(FrameworkError, match="pre-send"):
        asyncio.run(summarize_memory(repo, task, calls, identity))
    assert backend.sent == 1 and calls.rows()[0]["phase"] == "not_sent"
    assert calls.rows()[0]["reserved_microusd"] == 0
    assert asyncio.run(read_memory(repo, task, identity))["summary"]["status"] == "not_sent"
    backend.response = '{"kind":"working_summary","notes":"Preserve condition C"}'
    result = asyncio.run(summarize_memory(repo, task, calls, identity))
    assert result["summary"]["status"] == "ready" and backend.sent == 2
    row = calls.rows()[0]
    assert row["send_count"] == 2 and row["cost_microusd"] == 20 and row["reserved_microusd"] == 0
    (repo.workspace.root / "memory.sqlite").unlink()
    asyncio.run(rebuild_index(repo))
    assert asyncio.run(summarize_memory(repo, task, calls, identity))["summary"] == result["summary"]
    assert backend.sent == 2 and calls.rows() == [row]


def test_summary_cache_reuse_across_tasks_keeps_original_cost_owner(tmp_path, monkeypatch):
    source = memory_run(tmp_path)
    identity = grant(source, atom(source, "Necessary condition C. " * 250))
    backend = SummaryBackend('{"kind":"working_summary","notes":"Condition C remains necessary"}')
    monkeypatch.setattr("edara.framework.providers.model_factory.backend_for", lambda *a, **kw: backend)
    calls = AsyncCalls(source)
    first = asyncio.run(summarize_memory(source, source.root_task(), calls, identity))
    assert "content" not in first
    original = asyncio.run(read_memory(source, source.root_task(), identity))
    assert len(json.dumps(first)) < len(json.dumps(original))
    rows = calls.rows()
    settings = profile("literature_supported") | {"memory_contract": MEMORY_CONTRACT}
    repo = create_science_run(source.workspace, "literature_supported", "memory", settings=settings)
    new_calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError):
        asyncio.run(summarize_memory(repo, repo.root_task(), new_calls, identity))
    assert search(repo)["results"][0]["memory_id"] == identity
    second = asyncio.run(summarize_memory(repo, repo.root_task(), new_calls, identity))
    assert second["summary"] == first["summary"] and backend.sent == 1
    assert "content" not in second
    assert second["summary"]["operation_run_id"] == source.run_id
    assert second["summary"]["operation_task_id"] == source.root_task().task_id
    assert new_calls.rows() == [] and calls.rows() == rows


def test_pagination_retains_old_counterevidence(tmp_path):
    repo = memory_run(tmp_path)
    old = atom(repo, "oldcounterevidence remains unresolved")
    for number in range(24):
        atom(repo, f"new routine observation number {number}")
    found = search(repo, query="oldcounterevidence")
    assert found["total"] == 1 and found["results"][0]["reference"]["object_id"] == old
    first = search(repo, limit=10)
    second = search(repo, limit=10, offset=first["next_offset"])
    assert first["total"] == 25 and first["next_offset"] == 10 and second["next_offset"] == 20
    assert not {x["memory_id"] for x in first["results"]}.intersection(x["memory_id"] for x in second["results"])
