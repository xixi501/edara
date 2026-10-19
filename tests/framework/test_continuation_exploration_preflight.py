"""Check X41 historical exploration before any successor is allowed to send."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.failures import engineering_failure_category
from edara.framework.domain.review_failures import CORRECTABLE
from edara.framework.providers import live
from edara.framework.runtime.ownership import own_run
from edara.framework.storage import scientific_coverage
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import dump
from test_continuation_later_stages import later_stage
from test_live_execution import invoke
from test_scientific_continuation import facts, inputs_for, planned, stage, successor, switch


def enable(fixture, inputs):
    fixture.config = fixture.config.model_copy(update={
        "scientific_coverage_contract": "edara.scientific-coverage/v1"})
    inputs["target_config"] = fixture.config.model_dump(mode="json")


def test_x41_preflight_binds_exact_history_and_create_rechecks_it_without_sending(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    before, budget, sent = facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)
    assert "exploration_preflight" not in planned(fixture, inputs)
    enable(fixture, inputs)
    plan = planned(fixture, inputs)
    with fixture.repo.workspace.connection() as db:
        catalog = scientific_coverage.search_catalog(fixture.repo, db, "method", target_config=fixture.config)
    expected = {"contract": catalog["contract"], "fingerprint": catalog["fingerprint"],
        "scope_fingerprint": catalog["scope_fingerprint"], "searches": [
            {key: item[key] for key in ("run_id", "search_id", "proof_sha256")} for item in catalog["searches"]]}
    assert plan["exploration_preflight"] == expected and expected["searches"]
    assert planned(fixture, inputs) == plan
    altered = deepcopy(plan)
    altered["exploration_preflight"]["scope_fingerprint"] = "0" * 64
    altered["plan_sha256"] = digest({key: value for key, value in altered.items() if key != "plan_sha256"})
    with pytest.raises(FrameworkError) as rejected:
        successor(fixture, altered)
    assert rejected.value.code == "continuation_snapshot_changed"
    assert facts(fixture.repo) == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sent
    child = successor(fixture, plan)
    with child.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM operations WHERE run_id=?", (child.run_id,)).fetchone()
        assert not db.execute("SELECT 1 FROM searches WHERE run_id=?", (child.run_id,)).fetchone()
    assert facts(fixture.repo) == before and AsyncCalls(child).ledger.summary() == budget and len(fixture.sent) == sent


def test_original_search_identity_error_fails_x41_preparation_before_creation(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    enable(fixture, inputs)
    # Corrupt only this isolated fixture to verify the actual original-response
    # validator; preparation must report it without repairing saved history.
    with fixture.repo.workspace.transaction() as db:
        row = db.execute("SELECT * FROM searches WHERE run_id=?", (fixture.repo.run_id,)).fetchone()
        value = json.loads(row["data"])
        value["query"] = "A query that was never present in the original request."
        db.execute("UPDATE searches SET data=? WHERE run_id=? AND search_id=?",
                   (dump(value), fixture.repo.run_id, row["search_id"]))
        runs = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    before, budget, sent = facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)
    with pytest.raises(FrameworkError) as rejected:
        planned(fixture, inputs)
    assert rejected.value.code == "identity_conflict"
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == runs
        assert json.loads(db.execute("SELECT data FROM searches WHERE run_id=? AND search_id=?",
                                    (fixture.repo.run_id, row["search_id"])).fetchone()[0]) == value
    assert facts(fixture.repo) == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sent


def test_zero_send_root_identity_pause_hands_off_without_resetting_original_unknown(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original = fixture.repo
    original.pause(False)
    blocked = fixture.dispatch("candidate")
    async def lost(prepared, profile):
        fixture.sent.append(prepared)
        raise FrameworkError("outcome_unknown", "The original fake candidate request may have reached its provider.")
    monkeypatch.setattr(live, "send_raw", lost)
    with pytest.raises(FrameworkError) as unknown:
        fixture.execute(blocked)
    original.report_failure(blocked.task_id, unknown.value.code, str(unknown.value))
    # Model the recorded stopped boundary of run 56, with its uncertain send
    # untouched; the newly created engineering child itself has zero operations.
    with original.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
                   ("Offline fixture of the terminal predecessor with a retained unknown request.", original.run_id))
    enable(fixture, inputs)
    child = successor(fixture, planned(fixture, inputs))
    switch(fixture, child)
    with child.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM operations WHERE run_id=?", (child.run_id,)).fetchone()
        original_unknown = dict(db.execute("SELECT * FROM operations WHERE run_id=? AND phase='outcome_unknown'",
                                           (original.run_id,)).fetchone())
    history, budget, sent = facts(original), fixture.calls.ledger.summary(), len(fixture.sent)
    native_catalog = scientific_coverage.search_catalog
    def failed_observation(repo, db, target_id, **kwargs):
        if repo.run_id == child.run_id:
            raise FrameworkError("identity_conflict", "Injected original-search snapshot error before Policy dispatch.")
        return native_catalog(repo, db, target_id, **kwargs)
    # Exercise the real observation failure and durable root failure path. The
    # injected predicate models an engineering validator bug, not modified facts.
    monkeypatch.setattr(scientific_coverage, "search_catalog", failed_observation)
    with pytest.raises(FrameworkError) as failed:
        child.observe()
    assert failed.value.code == "identity_conflict"
    child.report_failure(child.root_task().task_id, failed.value.code, str(failed.value))
    with own_run(child.root):
        pass
    child.pause(True)
    monkeypatch.setattr(scientific_coverage, "search_catalog", native_catalog)
    assert engineering_failure_category("identity_conflict") == "engineering_protocol"
    assert "identity_conflict" not in CORRECTABLE
    before_child = facts(child)
    next_plan = planned(fixture, inputs_for(fixture, inputs["target_parser"]))
    grandchild = successor(fixture, next_plan)
    assert next_plan["exploration_preflight"]["searches"]
    assert facts(child) == before_child and facts(original) == history
    assert AsyncCalls(grandchild).ledger.summary() == budget and len(fixture.sent) == sent
    with grandchild.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM operations WHERE run_id IN (?,?)", (child.run_id, grandchild.run_id)).fetchone()
        assert dict(db.execute("SELECT * FROM operations WHERE operation_id=?",
                               (original_unknown["operation_id"],)).fetchone()) == original_unknown
    with pytest.raises(FrameworkError):
        invoke(AsyncCalls(child), child.root_task().task_id + "/forbidden-after-handoff")
    assert len(fixture.sent) == sent and facts(original) == history and AsyncCalls(grandchild).ledger.summary() == budget


def _zero_send_preview_child(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    enable(fixture, inputs)
    child = successor(fixture, planned(fixture, inputs))
    switch(fixture, child)
    child.report_failure(child.root_task().task_id, "identity_conflict", "Zero-send startup fixture.")
    with own_run(child.root):
        pass
    child.pause(True)
    return fixture, planned(fixture, inputs_for(fixture, inputs["target_parser"]))


def test_zero_send_wire_preview_reads_only_sealed_ancestor_requests(tmp_path, monkeypatch):
    import os
    import sys
    from tools.framework_live_attempt import _saved_generation_requests, _wire_preview
    fixture, plan = _zero_send_preview_child(tmp_path, monkeypatch)
    repo = fixture.repo
    before, budget, sent = facts(repo), fixture.calls.ledger.summary(), len(fixture.sent)
    profiles = set(fixture.config.models)
    assert _saved_generation_requests(repo.workspace.root, repo.run_id, profiles) == []
    requests = _saved_generation_requests(repo.workspace.root, repo.run_id, profiles, continuation_plan=plan)
    assert requests and all(row["request_owner_run_id"] != repo.run_id for row in requests)
    assert all(row["purpose"] not in {"judge_a", "judge_b"} for row in requests)
    proven = {row["key"]["operation_id"] for row in plan["provenance_rows"] if row["table"] == "operations"}
    assert {row["operation_id"] for row in requests} <= proven
    preview = tmp_path / "zero-send-preview"
    (preview / "config").mkdir(parents=True)
    (preview / "config/config.json").write_text(fixture.config.model_dump_json(), encoding="utf-8")
    result = _wire_preview(preview, Path(sys.executable), dict(os.environ),
        fixture.config.model_dump(mode="json"), "shared-campaign", repo.run_id, requests, 1000000)
    assert result["status"] == "ready" and result["sends"] == 0, result
    assert result["predecessor_run_id"] == repo.run_id
    assert all(row["request_owner_run_id"] != repo.run_id for row in result["results"])
    insufficient = _wire_preview(preview, Path(sys.executable), dict(os.environ),
        fixture.config.model_dump(mode="json"), "shared-campaign", repo.run_id, requests, 1)
    assert insufficient["status"] == "not_ready" and insufficient["sends"] == 0
    assert all(row.get("code") == "budget_exhausted" for row in insufficient["results"])
    assert facts(repo) == before and fixture.calls.ledger.summary() == budget and len(fixture.sent) == sent


@pytest.mark.parametrize("tamper", ["different_predecessor", "changed_operation_proof"])
def test_ancestor_wire_preview_cannot_replace_predecessor_or_change_sealed_proof(tmp_path, monkeypatch, tamper):
    from tools.framework_live_attempt import _saved_generation_requests, ToolFailure
    fixture, plan = _zero_send_preview_child(tmp_path, monkeypatch)
    original = facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)
    changed = deepcopy(plan)
    if tamper == "different_predecessor":
        changed["source_run_id"] = "not-the-authorized-predecessor"
    else:
        next(row for row in changed["provenance_rows"] if row["table"] == "operations")["row_sha256"] = "0" * 64
    changed["plan_sha256"] = digest({k:v for k,v in changed.items() if k != "plan_sha256"})
    with pytest.raises((FrameworkError, ToolFailure)):
        _saved_generation_requests(fixture.repo.workspace.root, fixture.repo.run_id,
                                   set(fixture.config.models), continuation_plan=changed)
    assert (facts(fixture.repo), fixture.calls.ledger.summary(), len(fixture.sent)) == original
