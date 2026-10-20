"""Selective frozen context still passes the actual worker and submit gates."""
import asyncio

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.context.builder import ContextBuilder, restore_dependencies, share_dependencies
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import TaskPackage
from edara.framework.profiles.proposal import profile
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible, _outputs
from edara.framework.runtime.proposal import execute_proposal_worker
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.run_repository import dump
from edara.framework.storage.workspace import Workspace
import test_proposal_storage as fixtures


CONTRACT = "edara.research-memory/v1"


def memory_run(tmp_path, name="proposal_supported", limit=100000):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("proposal", limit)
    workspace.configure_account("fake")
    return create_proposal_run(workspace, name, "proposal", settings={**profile(name), "memory_contract": CONTRACT})


def prepared_review(tmp_path, monkeypatch):
    monkeypatch.setattr(fixtures, "proposal_run", memory_run)
    repo, author, calls, result = fixtures.pending_candidate(tmp_path)
    repo.submit(author, result)
    candidate = next(record for record in repo.inspect("candidate") if record["task_id"] == author.task_id)
    task = author.model_copy(update={"task_id": author.task_id + ":memory-review", "role": "reviewer",
        "work_kind": "check_candidate", "package_id": author.package_id + ":memory-review",
        "input_artifact_ids": (candidate["artifact_id"],)})
    # Controlled immutable background fixture: real generated candidate content,
    # but a distinct historical family, with no independent acceptance fabricated.
    with repo.workspace.transaction() as db:
        historical = repo._put_proposal(db, author, "candidate", candidate["data"],
            family_id="unrelated-background", subject_id="unrelated-history-subject",
            bound_materials=candidate["bound_materials"])
        repo._put_proposal(db, author, "candidate", candidate["data"],
            family_id="unrelated-background", subject_id="unrelated-history-subject",
            bound_materials=candidate["bound_materials"])
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
        package = repo._make_proposal_package(db, task, historical_ids=(historical,))
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, task.package_id, task.task_id, dump(package)))
    assert historical in package.artifact_ids and historical not in package.mandatory_artifact_ids
    return repo, task, calls, historical


class OptionalReadModel(ProposalFakeModel):
    @staticmethod
    def _science_worker(messages):
        _, context, tools = visible(messages)
        optional = context.get("optional_artifacts", [])
        read_ids = {record["artifact_id"] for record in _outputs(tools, "read_artifact") if isinstance(record, dict)}
        if optional and optional[0]["artifact_id"] not in read_ids:
            return "read_artifact", {"artifact_id": optional[0]["artifact_id"]}
        return ProposalFakeModel._science_worker(messages)


class MemoryReadModel(ProposalFakeModel):
    @staticmethod
    def _science_worker(messages):
        _, _, tools = visible(messages)
        searches = _outputs(tools, "search_memory")
        if not searches:
            return "search_memory", {"query": "", "kind": "scientific", "limit": 3, "offset": 0}
        if not _outputs(tools, "read_memory"):
            return "read_memory", {"memory_id": searches[0]["results"][0]["memory_id"], "summarize": False}
        return ProposalFakeModel._science_worker(messages)


def execute(repo, task, calls):
    async def worker():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "memory-worker.sqlite")) as saver:
            return await execute_proposal_worker(task, repo, calls, saver)
    return asyncio.run(worker())


def test_optional_history_is_read_by_actual_worker_then_submitted_and_replayed(tmp_path, monkeypatch):
    repo, task, calls, historical = prepared_review(tmp_path, monkeypatch)
    package = repo.package(task)
    context = restore_dependencies(ContextBuilder(repo).build(task))
    assert historical not in {record["artifact_id"] for record in context["artifacts"]}
    assert context["optional_artifacts"][0]["artifact_id"] == historical
    assert "data" not in context["optional_artifacts"][0]
    assert historical not in {reading.artifact_id for reading in repo.proposal_reads(task.task_id)}
    from edara.framework.providers import model_factory
    original = model_factory.backend_for
    monkeypatch.setattr(model_factory, "backend_for", lambda bound_repo, bound_task, **kw:
        OptionalReadModel() if bound_task.task_id == task.task_id and not kw.get("purpose")
        else original(bound_repo, bound_task, **kw))
    result = execute(repo, task, calls)
    assert historical in {reading.artifact_id for reading in result.artifact_read_set}
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    assert repo.package(task) == package
    assert any(record["task_id"] == task.task_id and record["kind"] == "assessment"
               for record in repo.inspect("proposal"))
    rows, spent = calls.rows(), calls.ledger.summary()["spent_microusd"]
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    replay = execute(reopened, reopened.task(task.task_id), calls)
    assert reopened.submit(task, replay) == receipt
    assert calls.rows() == rows and calls.ledger.summary()["spent_microusd"] == spent


def test_selective_context_still_rejects_missing_mandatory_body(tmp_path, monkeypatch):
    repo, task, calls, _ = prepared_review(tmp_path, monkeypatch)
    package = repo.package(task)
    with repo.workspace.connection() as db:
        missing = next(identity for identity in package.mandatory_artifact_ids
                       if repo._any_artifact(db, identity)["kind"] == "statement")
    build = ContextBuilder.build
    def omit(self, bound_task):
        context = restore_dependencies(build(self, bound_task))
        if bound_task.task_id == task.task_id:
            context["artifacts"] = [row for row in context["artifacts"] if row["artifact_id"] != missing]
        return share_dependencies(context)
    monkeypatch.setattr(ContextBuilder, "build", omit)
    result = execute(repo, task, calls)
    with pytest.raises(FrameworkError) as error:
        repo.submit(task, result)
    assert error.value.code == "artifact_delivery"
    assert repo.receipt(task.task_id) is None


def test_optional_body_cannot_be_claimed_from_metadata_directory(tmp_path, monkeypatch):
    repo, task, calls, historical = prepared_review(tmp_path, monkeypatch)
    result = execute(repo, task, calls)
    assert historical not in {reading.artifact_id for reading in result.artifact_read_set}
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    assert historical not in {reading.artifact_id for reading in repo.proposal_reads(task.task_id)}


def test_worker_memory_search_and_read_use_real_tools_before_submit(tmp_path, monkeypatch):
    repo, task, calls, historical = prepared_review(tmp_path, monkeypatch)
    from edara.framework.providers import model_factory
    original = model_factory.backend_for
    monkeypatch.setattr(model_factory, "backend_for", lambda bound_repo, bound_task, **kw:
        MemoryReadModel() if bound_task.task_id == task.task_id and not kw.get("purpose")
        else original(bound_repo, bound_task, **kw))
    result = execute(repo, task, calls)
    assert repo.submit(task, result).status == "recorded"
    assert historical not in {reading.artifact_id for reading in result.artifact_read_set}
    with repo.workspace.connection() as db:
        names = [row[0] for row in db.execute("SELECT name FROM tools WHERE run_id=? AND task_id=? ORDER BY rowid",
            (repo.run_id, task.task_id))]
    assert names[:2] == ["search_memory", "read_memory"]
    assert "read_artifact" in names and "read_span" in names


def test_legacy_package_serialization_keeps_all_artifacts_mandatory():
    from edara.framework.context.builder import mandatory_artifact_ids
    value = TaskPackage(package_id="p", task_id="t", run_id="r", target_id="target", question="q",
        question_revision=1, evidence_revision=1, obligations=(), conditions=(), counterevidence=(), gaps=(),
        source_ids=(), document_ids=(), required_span_ids=(), artifact_ids=("current", "historical"))
    assert mandatory_artifact_ids(value) == value.artifact_ids
    encoded = value.model_dump(mode="json")
    assert "context_contract" not in encoded and "mandatory_artifact_ids" not in encoded
    assert TaskPackage.model_validate(encoded) == value
    with pytest.raises(ValueError, match="together"):
        TaskPackage.model_validate({**encoded, "context_contract": CONTRACT})


def test_dependency_closure_keeps_old_version_mandatory(tmp_path, monkeypatch):
    repo, task, _, historical = prepared_review(tmp_path, monkeypatch)
    package = repo.package(task)
    # The same old version becomes mandatory when the actual assigned object
    # explicitly depends on it; the selection cannot rely only on recency.
    with repo.workspace.transaction() as db:
        candidate_id = task.input_artifact_ids[0]
        record = repo._any_artifact(db, historical)
        db.execute("INSERT INTO proposal_dependencies VALUES (?,?,?,?,?)", (repo.run_id, candidate_id,
            historical, "artifact", record["content_hash"]))
        required = repo._mandatory_proposal_ids(db, task, package.artifact_ids,
            package.historical_artifact_ids)
    assert historical in required


def test_old_objections_and_counterevidence_are_not_recency_filtered():
    from types import SimpleNamespace
    from edara.framework.storage.proposal_context import ProposalContext
    records = {
        "current": {"current": True, "data": {}},
        "old-candidate": {"current": False, "data": {}},
        "objection": {"current": False, "data": {"findings": [{"artifact_id": "old-candidate",
            "reason": "Still unresolved", "blocking": True}]}},
        "counter": {"current": False, "data": {"relation": "contradicts", "atom_id": "old-atom"}},
        "old-atom": {"current": False, "data": {}},
        "background": {"current": False, "data": {"text": "Unrelated historical background"}},
    }
    repo = SimpleNamespace(_any_artifact=lambda db, key: records[key], _is_proposal=lambda db, key: False)
    task = SimpleNamespace(input_artifact_ids=("current",))
    required = ProposalContext._mandatory_proposal_ids(repo, None, task, set(records), set(records) - {"current"})
    assert set(required) == set(records) - {"background"}
