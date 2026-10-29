from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.p2.agents import rollback
from edara.framework.research.models import VersionRequest
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def _preview(svc, contract, target=None):
    return svc.preview_rollback({"target_version_id": target,
                                 "expected_selection_revision": svc.selection_revision(),
                                 "expected_topic_contract_version": contract["version_id"],
                                 "reason": "Undo the current selection"})


def _apply(svc, plan, key="rollback"):
    return svc.apply_rollback({"preview": json.loads(json.dumps(plan)), "idempotency_key": key,
                               "execution_context": {"source": "test", "actor": "tester"}})


def _restore_plan(svc, source, head, contract):
    return svc.preview_restore({"source_version_id": source["version_id"], "expected_head": head["version_id"],
        "topic_contract_version": contract["version_id"], "reason": "Restore the earlier scientific design"})


def _restore(svc, plan, key="restore"):
    return svc.restore_version({"preview": json.loads(json.dumps(plan)), "idempotency_key": key,
                                "execution_context": {"source": "test", "actor": "tester"}})


def test_selection_rollback_preserves_science_and_cost_and_monotonic_revision(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    approve(db, svc, version)
    svc.promote(promotion(svc, version))
    science = db.fetchall("SELECT * FROM research_versions")
    votes = db.fetchall("SELECT * FROM research_review_attempts")
    calls = db.fetchall("SELECT * FROM calls")
    plan = _preview(svc, contract)
    assert plan["applicable"]
    receipt = _apply(svc, plan)
    assert svc.current_selection() is None
    assert svc.selection_revision() == 2
    assert _apply(svc, plan) == receipt
    assert db.fetchall("SELECT * FROM research_versions") == science
    assert db.fetchall("SELECT * FROM research_review_attempts") == votes
    assert db.fetchall("SELECT * FROM calls") == calls
    command = promotion(svc, version).model_copy(update={"expected_selection_revision": 2,
                                                        "idempotency_key": "reselect"})
    svc.promote(command)
    assert svc.selection_revision() == 3


def test_rollback_preview_is_cas_bound_and_busy_execution_blocks(research):
    db, svc, contract = research
    first = svc.create_version(idea_request(contract))
    approve(db, svc, first)
    svc.promote(promotion(svc, first))
    plan = _preview(svc, contract)
    changed = svc.create_version(idea_request(contract, artifact="second", key="second").model_copy(
        update={"payload": {**first["payload"], "prediction": "A substantively different predicted observation."}}))
    approve(db, svc, changed)
    svc.promote(promotion(svc, changed, key="select-second"))
    with pytest.raises(FrameworkError) as error:
        _apply(svc, plan)
    assert error.value.code == "stale_snapshot"
    with execution_scope(db, kind="active_research", budget_microusd=0):
        assert "runtime_not_quiescent" in _preview(svc, contract)["blocking_reasons"]


def test_status_only_statepoint_is_historical_and_cannot_flip_status(research):
    db, svc, contract = research
    db.execute("INSERT INTO p2_statepoints VALUES(?,?,?,?)", ("legacy", "before_decision", '{"branches":{}}', "old"))
    db.conn.commit()
    before = db.conn.total_changes
    with pytest.raises(FrameworkError) as error:
        rollback(db, "legacy")
    assert error.value.code == "historical_statepoint"
    assert db.conn.total_changes == before


def test_preview_detects_selected_idea_head_edit_without_selection_change(research):
    db, svc, contract = research
    first = svc.create_version(idea_request(contract))
    approve(db, svc, first)
    svc.promote(promotion(svc, first))
    plan = _preview(svc, contract)
    svc.create_version(idea_request(contract, head=first["version_id"], key="edited", payload={
        **first["payload"], "prediction": "A revised prediction after the rollback preview."}))
    assert svc.selection_revision() == plan["selection_revision"]
    with pytest.raises(FrameworkError) as error:
        _apply(svc, plan)
    assert error.value.code == "stale_snapshot"


def test_restore_historical_content_appends_a_new_unreviewed_version(research):
    db, svc, contract = research
    first = svc.create_version(idea_request(contract))
    approve(db, svc, first)
    second = svc.create_version(idea_request(contract).model_copy(update={
        "expected_head": first["version_id"], "idempotency_key": "revise",
        "payload": {**first["payload"], "prediction": "A different prospective observation."}}))
    before = db.conn.total_changes
    records = db.fetchall("SELECT * FROM research_versions")
    votes, calls = db.fetchall("SELECT * FROM research_review_attempts"), db.fetchall("SELECT * FROM calls")
    plan = _restore_plan(svc, first, second, contract)
    assert db.conn.total_changes == before
    assert plan["applicable"]
    assert plan["source"]["content_hash"] == first["content_hash"]
    restored = _restore(svc, plan)
    assert _restore(svc, plan) == restored
    assert restored["revision_number"] == 3
    assert restored["payload"] == first["payload"]
    assert svc.get_version(first["version_id"]) == first
    assert svc.eligibility(restored["version_id"])["qualification"] == "undetermined"
    assert db.fetchall("SELECT * FROM research_versions ORDER BY rowid")[:2] == records
    assert db.fetchall("SELECT * FROM research_review_attempts") == votes
    assert db.fetchall("SELECT * FROM calls") == calls


@pytest.mark.parametrize("change", ["head", "dependency", "busy"])
def test_restore_rechecks_exact_dependencies_head_and_quiescence(research, change):
    db, svc, contract = research
    idea = svc.create_version(idea_request(contract))
    approve(db, svc, idea)
    svc.promote(promotion(svc, idea))
    method_request = VersionRequest(artifact_id="method", kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method", reason="Design the selected contrast",
        execution_context={"source": "test", "actor": "designer"},
        payload={"title": "Contrast method", "steps": ["Assign units to the contrasting conditions."],
                 "validation": ["Compare the preregistered observable."], "required_evidence": ["e1"]})
    first = svc.create_version(method_request)
    approve(db, svc, first)
    proposal = svc.create_version(VersionRequest(artifact_id="proposal", kind="proposal", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(first["version_id"],),
        idempotency_key="proposal", reason="Present the reviewed method",
        execution_context={"source": "test", "actor": "editor"},
        payload={"title": "Prospective contrast", "problem": "The contrast remains unresolved.",
                 "gap": "No controlled contrast is available.", "idea": "Measure the two contrasting conditions.",
                 "method": first["payload"]["steps"], "validation": first["payload"]["validation"],
                 "rq_coverage": {"rq-1": "direct"},
                 "claims": [{"section": "problem", "text": "A source observation motivates the design.", "evidence_ids": ["e1"]}]}))
    second = svc.create_version(method_request.model_copy(update={"expected_head": first["version_id"],
        "idempotency_key": "method-2", "payload": {**first["payload"], "steps": ["Use a different unit assignment."]}}))
    plan = _restore_plan(svc, first, second, contract)
    calls = db.fetchall("SELECT * FROM calls")
    assert plan["applicable"]
    assert proposal["version_id"] in plan["affected_version_ids"]
    assert plan["dependency_applicability"][0]["eligibility"]["qualification"] == "eligible"
    if change == "head":
        svc.create_version(method_request.model_copy(update={"expected_head": second["version_id"],
            "idempotency_key": "method-3", "payload": {**first["payload"], "steps": ["A third assignment."]}}))
    elif change == "dependency":
        svc.create_version(idea_request(contract, head=idea["version_id"], key="idea-edit",
            payload={**idea["payload"], "prediction": "A revised parent prediction."}))
        assert "dependency_stale" in _restore_plan(svc, first, second, contract)["blocking_reasons"]
    else:
        with execution_scope(db, kind="active_research", budget_microusd=0):
            busy = _restore_plan(svc, first, second, contract)
            assert "runtime_not_quiescent" in busy["blocking_reasons"]
            with pytest.raises(FrameworkError) as error:
                _restore(svc, busy)
            assert error.value.code == "restore_blocked"
            with pytest.raises(FrameworkError) as error:
                _restore(svc, plan)
            assert error.value.code == "stale_snapshot"
        assert db.fetchall("SELECT * FROM calls") == calls
        restored = _restore(svc, _restore_plan(svc, first, second, contract))
        assert restored["payload"] == first["payload"]
        assert svc.eligibility(idea["version_id"])["qualification"] == "eligible"
        assert db.fetchall("SELECT * FROM calls") == calls
        return
    with pytest.raises(FrameworkError) as error:
        _restore(svc, plan)
    assert error.value.code == "stale_snapshot"
    assert db.fetchall("SELECT * FROM calls") == calls
