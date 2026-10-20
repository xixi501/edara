"""An explicitly paused, settled control failure may hand off its lineage once."""
import base64
import json

import pytest
from langchain_core.messages import HumanMessage, messages_to_dict

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers.live import prepare_call, parse_response, meter_response
from edara.framework.runtime.ownership import own_run
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.research_progress import (
    failed_control_predecessor,
    settled_engineering_predecessor,
)
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import dump
from test_live_provider import profile, response
from test_proposal_storage import proposal_run
from test_science_storage import authorize, finish
from test_source_review_rework import failed_review, choose


def failed_control(tmp_path, *, handled_review=False):
    if handled_review:
        repo, failed, review_draft, _ = failed_review(tmp_path, proposal=True)
        child = choose(repo, "review")
        for span in repo.package(child).required_span_ids:
            repo.read_span(child, span)
        finish(repo, child, review_draft.model_copy(update={"reviews": tuple(
            item.model_copy(update={"verdict": "insufficient"}) for item in review_draft.reviews)}))
        assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    else:
        repo = proposal_run(tmp_path)
        finish(repo, authorize(repo, "acquire"))
    task = repo.root_task()
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    observed = repo.observe()
    messages = [HumanMessage(content=dump({"role": "policy", "goal": task.goal, "round_index": ordinal,
        "observation": observed.model_dump(mode="json"), "legal_actions": repo.legal_actions(observed)}))]
    frozen = profile(account_id=task.account_id, rate_group=task.rate_group, parameters={"max_tokens": 4096}, context_window=500000)
    prepared = prepare_call(frozen, messages, [])
    prepared = prepared.model_copy(update={"quote": prepared.quote.model_copy(update={"mode": "simulation"})})
    operation = task.task_id + f"/policy/{ordinal}/0"
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, task, {"messages": messages_to_dict(messages), "tools": [],
        "model_identity": "explicit-offline-policy-fixture", "prepared_call": prepared.model_dump(mode="json")}, prepared.quote)
    assert ledger.claim(operation).status == "granted"
    body = response(choices=[{"finish_reason": "length", "message": {
        "role": "assistant", "content": "", "reasoning_content": "Retained provider reasoning fixture."}}],
        usage={"prompt_tokens": 100, "completion_tokens": 4096, "total_tokens": 4196,
               "completion_tokens_details": {"reasoning_tokens": 4096}})
    raw = RawModelResponse(status_code=200, headers={}, body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
                           request_fingerprint=prepared.request_fingerprint)
    ledger.capture_raw(operation, raw.model_dump(mode="json"))
    ledger.settle_raw(operation, meter_response(raw, frozen))
    with pytest.raises(FrameworkError) as truncated:
        parse_response(raw, prepared=prepared)
    assert truncated.value.code == "model_output_truncated"
    repo.report_failure(task.task_id, truncated.value.code, str(truncated.value))
    with own_run(repo.root):
        pass  # A finished controller leaves its existing ownership lock intact.
    repo.pause(True)
    return repo, operation


def engineering_failed_control(tmp_path, failure_code):
    repo = proposal_run(tmp_path)
    finish(repo, authorize(repo, "acquire"))
    task = repo.root_task()
    repo.report_failure(task.task_id, failure_code, f"Retained engineering failure: {failure_code}")
    with own_run(repo.root):
        pass  # A finished controller leaves its existing ownership lock intact.
    repo.pause(True)
    return repo


def old_facts(repo):
    with repo.workspace.connection() as db:
        values = {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
            for table in ("runs", "tasks", "failures", "events", "commits", "science_commits", "science_reviews", "operations")}
        for table in ("attempts", "operation_scopes", "operation_raw_responses", "operation_metering"):
            values[table] = [tuple(row) for row in db.execute(f"SELECT t.* FROM {table} t JOIN operations o USING(operation_id) WHERE o.run_id=? ORDER BY t.rowid", (repo.run_id,))]
    values["owner_bytes"] = (repo.root / "owner.lock").read_bytes()
    values["blob_names"] = sorted(path.name for path in (repo.root / "blobs").glob("*.json"))
    return values


def successor(repo, *, predecessor=None):
    return create_proposal_run(repo.workspace, "proposal_supported", "proposal",
                               predecessor_run_id=repo.run_id if predecessor is None else predecessor)


@pytest.mark.parametrize("handled_review", [False, True])
def test_explicit_settled_failed_control_handoff_preserves_all_original_facts(tmp_path, handled_review):
    repo, operation = failed_control(tmp_path, handled_review=handled_review)
    original = old_facts(repo)
    with repo.workspace.connection() as db:
        proof = failed_control_predecessor(repo.workspace, db, repo.run_id)
        assert proof["failed_operation_id"] == operation
        assert proof["request_ref"]["run_id"] == proof["raw_response_ref"]["run_id"] == repo.run_id
        assert proof["send_count"] == 1 and proof["cost_microusd"] > 0
        assert bool(proof["handled_failure_task_ids"]) == handled_review
        assert db.execute("SELECT response_ref FROM operations WHERE operation_id=?", (operation,)).fetchone()[0] is None
    assert old_facts(repo) == original  # Pure qualification has no writes.
    created = successor(repo)
    assert old_facts(repo) == original
    with repo.workspace.connection() as db:
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "historical"
        assert db.execute("SELECT binding_kind,predecessor_run_id FROM research_run_bindings WHERE run_id=?", (created.run_id,)).fetchone()[:] == ("current", repo.run_id)
        assert json.loads(db.execute("SELECT value FROM metadata WHERE key=?", ("failed-control-predecessor:" + created.run_id,)).fetchone()[0]) == proof
    assert repo.snapshot()["observation"]["paused"] and not repo.snapshot()["observation"]["stopped"]
    with pytest.raises(FrameworkError) as retired:
        repo.pause(False)
    assert retired.value.code == "historical_run"
    with pytest.raises(FrameworkError):
        ResourceLedger(repo).prepare(repo.root_task().task_id + "/no-new-send", repo.root_task(), {"fixture": "forbidden"})
    original_row = ResourceLedger(repo).row(operation)
    from edara.framework.domain.workspace import Quote
    ResourceLedger(repo).prepare(operation, repo.root_task(), original_row["request"], Quote.model_validate(original_row["quote"]))
    with pytest.raises(FrameworkError) as changed:
        ResourceLedger(repo).prepare(operation, repo.root_task(), {"changed": "historical request"}, Quote.model_validate(original_row["quote"]))
    assert changed.value.code == "identity_conflict"
    assert ResourceLedger(repo).claim(operation).status == "received"  # Saved bytes may be inspected, never resent.
    assert old_facts(repo) == original
    with pytest.raises(FrameworkError):
        successor(repo)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2


@pytest.mark.parametrize(
    "failure_code",
    ["scientific_change_in_format_repair", "invalid_model_output"],
)
def test_settled_engineering_pause_can_handoff_once(tmp_path, failure_code):
    repo = engineering_failed_control(tmp_path, failure_code)
    original = old_facts(repo)
    with repo.workspace.connection() as db:
        proof = settled_engineering_predecessor(repo.workspace, db, repo.run_id)
        assert proof is not None
        assert proof["failure_code"] == failure_code
        assert proof["engineering_category"] == "engineering_protocol"
        assert proof["pending_task_ids"] == []
    assert old_facts(repo) == original  # Qualification is read-only.

    created = successor(repo)
    assert old_facts(repo) == original
    with repo.workspace.connection() as db:
        assert db.execute(
            "SELECT binding_kind FROM research_run_bindings WHERE run_id=?",
            (repo.run_id,),
        ).fetchone()[0] == "historical"
        assert tuple(db.execute(
            "SELECT binding_kind,predecessor_run_id FROM research_run_bindings WHERE run_id=?",
            (created.run_id,),
        ).fetchone()) == ("current", repo.run_id)
        assert json.loads(db.execute(
            "SELECT value FROM metadata WHERE key=?",
            ("settled-control-predecessor:" + created.run_id,),
        ).fetchone()[0]) == proof
    assert repo.snapshot()["observation"]["paused"]
    assert not repo.snapshot()["observation"]["stopped"]
    with pytest.raises(FrameworkError) as retired:
        repo.pause(False)
    assert retired.value.code == "historical_run"
    with pytest.raises(FrameworkError):
        successor(repo)


def test_prepare_qualification_uses_the_same_read_only_proof(tmp_path):
    repo = engineering_failed_control(tmp_path, "scientific_change_in_format_repair")
    from tools.framework_live_attempt import _settled_predecessor_proof

    with repo.workspace.connection() as db:
        expected = settled_engineering_predecessor(repo.workspace, db, repo.run_id)
    original = old_facts(repo)
    assert _settled_predecessor_proof(repo.workspace.root, repo.run_id) == expected
    assert old_facts(repo) == original


@pytest.mark.parametrize("invalid", ["not_paused", "healthy_pause", "scientific_root_failure", "unhandled_child_failure", "pending_child",
    "unknown", "unsettled", "unbilled", "held", "running_job", "missing_raw", "wrong_fingerprint", "wrong_raw_run", "completed_response"])
def test_only_the_observed_settled_root_control_failure_can_be_a_paused_predecessor(tmp_path, invalid):
    repo, operation = failed_control(tmp_path)
    with repo.workspace.transaction() as db:
        if invalid == "not_paused":
            db.execute("UPDATE runs SET paused=0 WHERE run_id=?", (repo.run_id,))
        elif invalid == "healthy_pause":
            db.execute("DELETE FROM failures WHERE run_id=?", (repo.run_id,))
        elif invalid == "scientific_root_failure":
            db.execute("UPDATE failures SET code='policy_no_progress' WHERE run_id=? AND task_id=?", (repo.run_id, repo.root_task().task_id))
        elif invalid in {"pending_child", "unhandled_child_failure"}:
            pending = repo.root_task().model_copy(update={"task_id": repo.run_id + ":unfinished", "role": "evidence", "work_kind": "acquire", "parent_task_id": repo.root_task().task_id})
            db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, pending.task_id, dump(pending)))
            if invalid == "unhandled_child_failure":
                db.execute("INSERT INTO failures VALUES (?,?,?,?)", (repo.run_id, pending.task_id, "invalid_model_output", "Unresolved child failure"))
        elif invalid in {"unknown", "unsettled"}:
            db.execute("UPDATE operations SET phase=? WHERE operation_id=?", ("outcome_unknown" if invalid == "unknown" else "received_unsettled", operation))
        elif invalid == "unbilled":
            db.execute("UPDATE operations SET cost=NULL WHERE operation_id=?", (operation,))
        elif invalid == "held":
            db.execute("UPDATE operations SET hold=1 WHERE operation_id=?", (operation,))
        elif invalid == "running_job":
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?)", (repo.run_id, repo.root_task().task_id, "{}", dump({"status": "running"}), operation))
        elif invalid == "missing_raw":
            db.execute("DELETE FROM operation_raw_responses WHERE operation_id=?", (operation,))
        elif invalid in {"wrong_fingerprint", "wrong_raw_run"}:
            reference = json.loads(db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation,)).fetchone()[0])
            if invalid == "wrong_raw_run":
                reference["run_id"] = "f" * 32
            else:
                from edara.framework.domain.workspace import ScopedBlob
                raw = repo.blobs.get(ScopedBlob.model_validate(reference))
                raw["request_fingerprint"] = "another-request"
                reference = repo.blobs.put(raw).model_dump(mode="json")
            db.execute("UPDATE operation_raw_responses SET reference=? WHERE operation_id=?", (dump(reference), operation))
        elif invalid == "completed_response":
            db.execute("UPDATE operations SET response_ref=request_ref WHERE operation_id=?", (operation,))
    original = old_facts(repo)
    with repo.workspace.connection() as db:
        assert failed_control_predecessor(repo.workspace, db, repo.run_id) is None
    with pytest.raises(FrameworkError):
        successor(repo)
    assert old_facts(repo) == original
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_failure_requires_explicit_predecessor_and_cannot_overlap_an_owner(tmp_path):
    repo, _ = failed_control(tmp_path)
    with pytest.raises(FrameworkError):
        repo.workspace.create_run("proposal_supported", "proposal")
    with own_run(repo.root):
        with pytest.raises(FrameworkError) as owned:
            successor(repo)
    assert owned.value.code == "run_owned"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_nondesignated_current_binding_still_blocks_overlap(tmp_path):
    repo, _ = failed_control(tmp_path)
    # An inconsistent second current owner must not be hidden by choosing the
    # otherwise-qualified failed predecessor. This is an adversarial fixture.
    from edara.framework.storage.science_repository import create_science_run
    extra = create_science_run(repo.workspace, "literature_supported", "proposal")
    with repo.workspace.transaction() as db:
        goal = repo._goal(db, "method")
        db.execute("INSERT INTO proposal_goals VALUES (?,?,?,?)", (extra.run_id, "method", extra.run_id + ":goal", dump(goal)))
        lineage = db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0]
        db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'current',NULL)", (extra.run_id, "method", lineage))
        db.execute("UPDATE runs SET paused=1 WHERE run_id=?", (extra.run_id,))
    with pytest.raises(FrameworkError) as blocked:
        successor(repo)
    assert blocked.value.code == "research_lineage_active"
