"""Report storage boundaries exercised with actual graph grants and model records."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import shutil

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.reporting import ReportBasis, ReportDraft, ReportResult, ReportTaskPackage
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.runtime.host import run
from edara.framework.runtime.reporting import execute_report_worker
from edara.framework.reporting.catalog import report_directory
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.report_snapshots import freeze_report_inputs, get_snapshot, scope_fingerprint
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace, dump


class BoundaryReached(RuntimeError):
    pass


def prepare_report_seed(root):
    workspace = Workspace.create(root)
    workspace.create_campaign("reports", 1000000)
    workspace.configure_account("fake")
    repo = workspace.create_run("report_proposal", "reports")
    selected = []

    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "before_worker" and task.work_kind == "write_report":
            selected.append(task.task_id)
            raise BoundaryReached("authorized-report")

    with pytest.raises(BoundaryReached, match="authorized-report"):
        asyncio.run(run(repo, AsyncCalls(repo), hooks=hook))
    assert len(selected) == 1
    assert repo.receipt(selected[0]) is None
    assert repo.inspect("selection")
    assert not repo.inspect("report")
    return {"root": root, "run_id": repo.run_id, "task_id": selected[0]}


def copy_seed(seed, destination):
    shutil.copytree(seed["root"], destination)
    repo = Workspace(destination).run(seed["run_id"])
    return repo, repo.task(seed["task_id"]), AsyncCalls(repo)


@pytest.fixture(scope="module")
def report_seed(tmp_path_factory):
    return prepare_report_seed(tmp_path_factory.mktemp("report-seed") / "workspace")


def execute(task, repo, calls):
    async def worker():
        serde = JsonPlusSerializer(allowed_msgpack_modules=[("edara.framework.domain.reporting", "ReportDraft")])
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            saver.serde = serde
            return await execute_report_worker(task, repo, calls, saver)
    return asyncio.run(worker())


@pytest.fixture(scope="module")
def author_seed(report_seed, tmp_path_factory):
    root = tmp_path_factory.mktemp("report-author") / "workspace"
    repo, task, calls = copy_seed(report_seed, root)
    result = execute(task, repo, calls)
    assert repo.receipt(task.task_id) is None
    assert result.read_set and result.artifact_read_set
    return {**report_seed, "root": root, "result": result.model_dump(mode="json")}


@pytest.fixture
def authored(author_seed, tmp_path):
    repo, task, calls = copy_seed(author_seed, tmp_path / "workspace")
    return repo, task, calls, ReportResult.model_validate(author_seed["result"])


def record_response(repo, task, calls, result, *, draft=None, transform=None, delivered=True, suffix="attack"):
    """Adversarial content still crosses the real prepare/send/capture/settle boundary."""
    draft = draft or result.draft
    package = deepcopy(repo.report_package(task))
    bodies = package["snapshot"]["basis"]
    package["snapshot"] = report_directory(package["snapshot"])
    package.update(kind="report_package", work_kind=task.work_kind)
    if transform:
        transform(package)
    messages = [HumanMessage(content=dump(package))]
    if delivered:
        messages.extend(ToolMessage(content=dump(basis), name="read_quantity" if basis["kind"] == "quantity" else "read_claim_basis",
                                    tool_call_id="delivered-" + basis["key"]) for basis in bodies)

    async def send():
        return AIMessage(content=draft.model_dump_json(), response_metadata={"simulation_cost_microusd": 20})
    operation = task.task_id + "/adversarial/" + suffix
    asyncio.run(calls.invoke(operation, task, messages, [], send, model_identity="report-boundary-fixture/v1"))
    return result.model_copy(update={"draft": draft, "call_ids": (operation,)}), operation


def assert_no_report_commit(repo, task, operation=None):
    assert repo.receipt(task.task_id) is None
    assert not repo.inspect("report") and not repo.inspect("report_review")
    if operation:
        row = ResourceLedger(repo).row(operation)
        assert row["response"] is not None and row["cost_microusd"] == 20
        assert row["consumed_by"] == ()


def test_author_cannot_change_role_or_approve_own_report(authored):
    repo, task, calls, result = authored
    with pytest.raises(FrameworkError) as changed_role:
        repo.submit(task.model_copy(update={"role": "reviewer"}), result)
    assert changed_role.value.code == "unauthorized"
    forged = ReportDraft(kind="review_report", review={"report_id": "invented", "verdict": "accepted",
        "items": (), "covered_blocks": (), "disclosure_keys": (), "reason": "The author approves this report."})
    bad, operation = record_response(repo, task, calls, result, draft=forged)
    with pytest.raises(FrameworkError) as self_approval:
        repo.submit(task, bad)
    assert self_approval.value.code == "scope_violation"
    assert_no_report_commit(repo, task, operation)
    with pytest.raises(FrameworkError):
        repo.read_artifact(task, result.artifact_read_set[0].artifact_id)


@pytest.mark.parametrize("change", ["basis", "span", "artifact", "snapshot"])
def test_declared_read_sets_and_snapshot_cannot_replace_actual_dependencies(authored, change):
    repo, task, _, result = authored
    if change == "basis":
        bad = result.model_copy(update={"basis_read_keys": result.basis_read_keys[1:]})
    elif change == "span":
        read = result.read_set[0].model_copy(update={"text_sha256": "f" * 64})
        bad = result.model_copy(update={"read_set": (read, *result.read_set[1:])})
    elif change == "artifact":
        read = result.artifact_read_set[0].model_copy(update={"content_hash": "f" * 64})
        bad = result.model_copy(update={"artifact_read_set": (read, *result.artifact_read_set[1:])})
    else:
        bad = result.model_copy(update={"snapshot_id": "another-snapshot"})
    with pytest.raises(FrameworkError) as rejected:
        repo.submit(task, bad)
    assert rejected.value.code == ("scope_violation" if change == "snapshot" else "unbound_source")
    assert_no_report_commit(repo, task)


@pytest.mark.parametrize("attack", ["no_bodies", "different_snapshot", "missing_disclosure"])
def test_actual_prepared_messages_must_include_the_exact_snapshot_and_read_bodies(authored, attack):
    repo, task, calls, result = authored
    def change(package):
        if attack == "different_snapshot": package["snapshot"]["snapshot_id"] = "foreign-snapshot"
        if attack == "missing_disclosure": package["snapshot"]["disclosures"] = []
    bad, operation = record_response(repo, task, calls, result, transform=change, delivered=attack != "no_bodies")
    with pytest.raises(FrameworkError) as rejected:
        repo.submit(task, bad)
    assert rejected.value.code == ("unread_evidence" if attack == "no_bodies" else "unbound_context")
    assert_no_report_commit(repo, task, operation)


@pytest.mark.parametrize("attack", ["wrong_number", "false_quantity", "wrong_quote"])
def test_saved_author_response_cannot_forge_numbers_or_quotes(authored, attack):
    repo, task, calls, result = authored
    value = result.draft.model_dump(mode="json")
    claims = value["content"]["claims"]
    span_claim = next(claim for claim in claims if claim["kind"] == "literature")
    if attack == "wrong_number":
        claims[0]["text"] = "The measured improvement was 0.99."
    elif attack == "false_quantity":
        span_claim["text"] = "The measured value is {{quantity:" + span_claim["basis_keys"][0] + "}}."
    else:
        span_claim["quote"] = "A fabricated statement absent from the original source."
    bad, operation = record_response(repo, task, calls, result, draft=ReportDraft.model_validate(value))
    with pytest.raises(FrameworkError) as rejected:
        repo.submit(task, bad)
    assert rejected.value.code == "report_binding"
    assert_no_report_commit(repo, task, operation)


def test_cross_run_task_snapshot_report_and_response_access_is_refused(authored):
    repo, task, _, result = authored
    receipt = repo.submit(task, result)
    report = repo.inspect("report")[0]
    other = repo.workspace.create_run("report_proposal", "reports")
    with pytest.raises(FrameworkError): other.report_package(task)
    with pytest.raises(FrameworkError): other.read_claim_basis(task, result.basis_read_keys[0])
    with other.workspace.connection() as db:
        with pytest.raises(FrameworkError): get_snapshot(other, db, result.snapshot_id)
        with pytest.raises(FrameworkError): other._report_record(db, report["artifact_id"])
        with pytest.raises(FrameworkError): other._operation(db, result.call_ids[0])
    with pytest.raises(FrameworkError): other.blobs.get(receipt.content)
    assert not other.inspect("report")


@pytest.mark.parametrize("record_kind", ["snapshot", "artifact"])
def test_corrupt_stored_snapshot_or_artifact_does_not_become_new_report_evidence(authored, record_kind):
    repo, task, _, result = authored
    with repo.workspace.transaction() as db:
        if record_kind == "snapshot":
            row = db.execute("SELECT data FROM report_snapshots WHERE run_id=? AND snapshot_id=?", (repo.run_id, result.snapshot_id)).fetchone()
            envelope = json.loads(row[0])
            envelope["snapshot"]["disclosures"] = []
            db.execute("UPDATE report_snapshots SET data=? WHERE run_id=? AND snapshot_id=?", (dump(envelope), repo.run_id, result.snapshot_id))
        else:
            identity = result.artifact_read_set[0].artifact_id
            row = db.execute("SELECT data FROM proposal_artifacts WHERE run_id=? AND artifact_id=?", (repo.run_id, identity)).fetchone()
            record = json.loads(row[0])
            record["data"]["forged_field"] = "Not the immutable source content"
            db.execute("UPDATE proposal_artifacts SET data=? WHERE run_id=? AND artifact_id=?", (dump(record), repo.run_id, identity))
    with pytest.raises(FrameworkError) as rejected:
        repo.submit(task, result)
    assert rejected.value.code == "corrupt_state"
    assert repo.receipt(task.task_id) is None


def test_relevant_invalidation_records_stale_draft_and_consumes_original_cost_once(authored):
    repo, task, calls, result = authored
    package = repo.report_package(task)
    method = next(b for b in package["snapshot"]["basis"] if b["kind"] == "artifact" and b["data"]["kind"] == "method")
    with repo.workspace.transaction() as db:
        repo._invalidate(db, method["object_id"], "deterministic-related-change", "The method dependency changed while its report was in flight")
    before = calls.rows()
    receipt = repo.submit(task, result)
    assert receipt.status == "stale" and not repo.inspect("report")
    assert repo.blobs.get(receipt.content) == result.draft.model_dump(mode="json")
    assert repo.submit(task, result) == receipt
    after = {r["operation_id"]: r for r in calls.rows()}
    for row in before:
        assert after[row["operation_id"]]["cost_microusd"] == row["cost_microusd"]
        assert after[row["operation_id"]]["send_count"] == row["send_count"]
    assert all(after[operation]["consumed_by"] == (receipt.commit_id,) for operation in result.call_ids)


def test_unrelated_target_configuration_does_not_invalidate_report(authored):
    repo, task, _, result = authored
    with repo.workspace.transaction() as db:
        before = scope_fingerprint(repo, db, task.target_id)
        question = dict(repo._question(db, task.target_id))
        goal = deepcopy(repo._goal(db, task.target_id))
        goal["lineage_id"] = repo.run_id + ":goal:unrelated"
        goal["problem"]["question"] = "A separate unrelated research question"
        db.execute("INSERT INTO questions VALUES (?,?,?,?,?,?)", (repo.run_id, "unrelated", question["data"], 1, 0, 0))
        db.execute("INSERT INTO proposal_goals VALUES (?,?,?,?)", (repo.run_id, "unrelated", goal["lineage_id"], dump(goal)))
        assert scope_fingerprint(repo, db, task.target_id) == before
    assert repo.submit(task, result).status == "recorded"


def advance_to_worker(repo, calls, kind):
    selected = []
    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "before_worker" and task.work_kind == kind:
            selected.append(task)
            raise BoundaryReached(kind)
    with pytest.raises(BoundaryReached, match=kind):
        asyncio.run(run(repo, calls, resume=True, hooks=hook))
    assert len(selected) == 1
    return selected[0]


def test_review_must_bind_the_exact_author_content_in_actual_requests(authored):
    repo, task, calls, result = authored
    repo.submit(task, result)
    reviewer = advance_to_worker(repo, calls, "review_report")
    reviewed = execute(reviewer, repo, calls)
    def change(package):
        package["content"]["claims"][0]["text"] = "A different report, which is not the report being approved."
    bad, operation = record_response(repo, reviewer, calls, reviewed, transform=change)
    with pytest.raises(FrameworkError) as rejected:
        repo.submit(reviewer, bad)
    assert rejected.value.code == "unbound_context"
    assert repo.receipt(reviewer.task_id) is None
    assert ResourceLedger(repo).row(operation)["consumed_by"] == ()


def test_one_report_revision_is_independently_reviewed_and_not_reset_by_new_snapshot(authored):
    repo, task, calls, result = authored
    value = result.draft.model_dump(mode="json")
    value["content"]["claims"][0]["text"] = "This method succeeds in every possible population."
    bad, _ = record_response(repo, task, calls, result, draft=ReportDraft.model_validate(value))
    repo.submit(task, bad)
    finished_review = []
    async def hook(boundary, task_id):
        current = repo.task(task_id)
        if boundary == "after_science_commit" and current.work_kind == "review_report":
            review = repo.inspect("report_review")[-1]
            if review["draft"]["review"]["verdict"] == "accepted":
                finished_review.append(review)
                raise BoundaryReached("revised-and-reviewed")
    with pytest.raises(BoundaryReached, match="revised-and-reviewed"):
        asyncio.run(run(repo, calls, resume=True, hooks=hook))
    revisions = [t for t in repo.tasks() if t.work_kind == "revise_report"]
    assert len(revisions) == 1 and repo.receipt(revisions[0].task_id).status == "recorded"
    reports, reviews = repo.inspect("report"), repo.inspect("report_review")
    assert len(reports) == len(reviews) == 2
    first_keys = {f["key"] for f in reviews[0]["draft"]["review"]["findings"]}
    assert first_keys and set(reviews[-1]["draft"]["review"]["resolved_finding_keys"]) == first_keys
    assert reports[0]["draft"]["content"]["claims"][1:] == reports[1]["draft"]["content"]["claims"][1:]
    # A newly recorded external scientific failure changes the report scope,
    # but cannot manufacture another report revision allowance.
    science_task = next(t for t in repo.tasks() if t.work_kind == "plan")
    repo.report_failure(science_task.task_id, "injected_external_diagnostic", "A later independent resource diagnostic is unresolved")
    with repo.workspace.transaction() as db:
        snapshot = freeze_report_inputs(repo, db, (task.target_id,))
    assert snapshot.snapshot_id != result.snapshot_id
    view = next(v for v in repo.observe().research if v["target_id"] == task.target_id)
    assert view["report"]["revision_used"]
    assert all(a["work_kind"] != "revise_report" for action in repo.legal_actions(repo.observe()) for a in action.get("assignments", []))
    second_author = advance_to_worker(repo, calls, "write_report")
    second = execute(second_author, repo, calls)
    assert second.snapshot_id == snapshot.snapshot_id
    changed = second.draft.model_dump(mode="json")
    changed["content"]["claims"][0]["text"] = "This method is now guaranteed for every possible population."
    second_bad, _ = record_response(repo, second_author, calls, second, draft=ReportDraft.model_validate(changed), suffix="second-snapshot")
    assert repo.submit(second_author, second_bad).status == "recorded"
    second_reviewer = advance_to_worker(repo, calls, "review_report")
    second_review = execute(second_reviewer, repo, calls)
    assert second_review.draft.review.verdict != "accepted" and second_review.draft.review.findings
    repo.submit(second_reviewer, second_review)
    observation = repo.observe()
    assert next(v for v in observation.research if v["target_id"] == task.target_id)["report"]["revision_used"]
    assert all(a["work_kind"] != "revise_report" for action in repo.legal_actions(observation) for a in action.get("assignments", []))
    assert len([t for t in repo.tasks() if t.work_kind == "revise_report"]) == 1


def quantity_report(report_seed, tmp_path):
    """A storage-only fixed analysis fixture: no Docker or scientific model execution."""
    from edara.framework.domain.proposal import ArtifactRead
    repo, old, calls = copy_seed(report_seed, tmp_path / "workspace")
    with repo.workspace.transaction() as db:
        snapshot = get_snapshot(repo, db, repo._package(db, old).snapshot_id)
        identity = repo._put_proposal(db, old, "analysis_result", {"n": 2, "estimate": -1,
            "units": [{"unit_id": unit, "baseline": 1, "candidate": 2, "improvement": -1} for unit in ("a", "b")]})
        artifact = repo._any_artifact(db, identity)
        keys = {"aggregate": "quantity-aggregate", "a": "quantity-unit-a", "b": "quantity-unit-b"}
        values = tuple(ReportBasis(key=key, kind="quantity", target_id=old.target_id,
            object_id=identity, content_hash=artifact["content_hash"], data={
                "value": -1, "unit": "squared_error", "key": "estimate" if name == "aggregate" else "improvement",
                "unit_id": None if name == "aggregate" else name, "analysis_id": identity,
                "verification_status": "incomplete", "scientific_observation": "not_assessable"}) for name, key in keys.items())
        snapshot = snapshot.model_copy(update={"snapshot_id": snapshot.snapshot_id + "-quantities",
            "basis": (*snapshot.basis, *values),
            "dependencies": (*snapshot.dependencies, ArtifactRead(artifact_id=identity,
                content_hash=artifact["content_hash"], kind="analysis_result")),
            "view_fingerprints": {old.target_id: scope_fingerprint(repo, db, old.target_id)}})
        ref = repo.blobs.put(snapshot.model_dump(mode="json"))
        db.execute("INSERT INTO report_snapshots VALUES (?,?,?)", (repo.run_id, snapshot.snapshot_id,
            dump({"snapshot": snapshot.model_dump(mode="json"), "content": ref.model_dump(mode="json")})))
        db.execute("INSERT INTO report_sessions VALUES (?,?,?)", (repo.run_id, snapshot.snapshot_id,
            dump({"target_id": old.target_id, "snapshot_id": snapshot.snapshot_id,
                  "report_id": None, "review_id": None, "verdict": "not_reviewed"})))
    task = catalog_task(repo, old, snapshot.snapshot_id, "write_report")
    return repo, task, calls, keys


def catalog_task(repo, original, snapshot_id, kind, report_id=None):
    identity = original.task_id + ":catalog:" + kind
    task = original.model_copy(update={"task_id": identity, "package_id": identity + ":package",
        "work_kind": kind, "role": "reviewer" if kind == "review_report" else "design"})
    package = ReportTaskPackage(package_id=task.package_id, task_id=identity, run_id=repo.run_id,
        target_id=task.target_id, snapshot_id=snapshot_id, report_id=report_id)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, identity, dump(task)))
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, package.package_id, identity, dump(package)))
    return task


def test_quantity_directory_is_only_location_metadata_and_selected_units_remain_readable(report_seed, tmp_path):
    repo, task, _, keys = quantity_report(report_seed, tmp_path)
    snapshot = repo.report_package(task)["snapshot"]
    original = deepcopy(snapshot)
    directory = report_directory(snapshot)
    assert snapshot == original
    assert {key: value for key, value in directory.items() if key != "basis"} == {
        key: value for key, value in snapshot.items() if key != "basis"}
    quantities = {item["key"]: item for item in directory["basis"] if item["kind"] == "quantity"}
    assert all("data" not in item for item in directory["basis"])
    assert quantities[keys["a"]]["quantity"] == {"key": "improvement", "unit_id": "a",
        "analysis_id": quantities[keys["a"]]["object_id"]}
    assert all(set(item["quantity"]) == {"key", "unit_id", "analysis_id"} for item in quantities.values())
    assert repo.report_reads(task.task_id) == ()
    selected = repo.read_quantity(task, keys["a"])
    assert selected["data"]["value"] == -1 and selected["data"]["unit_id"] == "a"
    assert repo.report_reads(task.task_id) == (keys["a"],)
    assert any(read.artifact_id == selected["object_id"] for read in repo.proposal_reads(task.task_id))


@pytest.mark.parametrize("include_unit", [False, True])
def test_report_workers_read_only_needed_quantities_without_losing_other_evidence(report_seed, tmp_path, include_unit):
    repo, task, calls, keys = quantity_report(report_seed, tmp_path)
    snapshot = repo.report_package(task)["snapshot"]
    non_quantity = {item["key"] for item in snapshot["basis"] if item["kind"] != "quantity"}
    result = execute(task, repo, calls)
    assert set(result.basis_read_keys) == non_quantity | {keys["aggregate"]}
    own_model_calls = [row for row in calls.rows() if row["task_id"] == task.task_id and row["kind"] == "model"
                       and "/summary/" not in row["operation_id"]]
    assert len(own_model_calls) == len(result.basis_read_keys) + 1
    if include_unit:
        # Explicitly author a per-unit table entry after an actual authorized read.
        repo.read_quantity(task, keys["a"])
        value = result.draft.model_dump(mode="json")
        value["content"]["tables"][0]["quantity_keys"].append(keys["a"])
        result = result.model_copy(update={"basis_read_keys": repo.report_reads(task.task_id),
            "artifact_read_set": repo.proposal_reads(task.task_id)})
        result, _ = record_response(repo, task, calls, result, draft=ReportDraft.model_validate(value), suffix="unit-table")
    assert repo.submit(task, result).status == "recorded"
    report = next(record for record in repo.inspect("report") if record["task_id"] == task.task_id)
    reviewer = catalog_task(repo, task, result.snapshot_id, "review_report", report["artifact_id"])
    reviewed = execute(reviewer, repo, calls)
    wanted = non_quantity | {keys["aggregate"]} | ({keys["a"]} if include_unit else set())
    assert set(reviewed.basis_read_keys) == wanted
    assert keys["b"] not in reviewed.basis_read_keys
    assert reviewed.draft.review.verdict == "accepted"
    assert set(reviewed.draft.review.disclosure_keys) == {item["key"] for item in snapshot["disclosures"]}
    assert repo.submit(reviewer, reviewed).status == "recorded"
