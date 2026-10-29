"""Atom supplementation participates in existing scientific accounting."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import atom_evidence as atoms
from tests.framework.test_policy_science import _job, _science
from tests.framework.test_research_versions import research


def _decision(db, science, mandate, *, atom_id="e1", need="support", query="controlled mechanism observation"):
    RuntimeService(db.conn).initialize()
    science.sync_families()
    target = atoms.make_target(atoms.atom_binding(db.conn, atom_id), need,
        "Sources measuring the same mechanism under explicit conditions", {})
    return {"action": "seek_evidence", "mandate_version": mandate["version_id"], "target": atom_id,
        "problem_ids": [science.observation()["problems"][0]["problem_id"]],
        "strategy": {"kind": "supplement", "mechanism": "Inspect the atom's unresolved relationship"},
        "parameters": {"queries": [query], "max_results": 4, "evidence_target": target}}


def _complete(db, command, job_id, *, cards=(), **extra):
    target = command["parameters"]["evidence_target"]
    atoms.begin_round(db.conn, target, job_id, command["parameters"]["queries"])
    result = atoms.finish_round(db.conn, target, job_id, {"status": "done", "protocol": atoms.PROTOCOL,
        "evidence_target": target, "cards": list(cards), "acquisition_failures": [], "search_failures": [], **extra})
    with db.transaction() as conn:
        conn.execute("UPDATE jobs SET status='done',result=? WHERE job_id=?", (json.dumps(result), job_id))
    return result


def _card(relation="contradicts", verdict="accepted_with_limits"):
    return {"source_identity": "fixed-content", "quote": "The comparison reversed under the stated condition.",
        "actual_relation": relation, "review_verdict": verdict, "review_id": "fixture-independent-review",
        "independence": "not_established", "limitations": ["One source setting"]}


@pytest.mark.parametrize("changed", [{"atom_id": "e2"}, {"need": "counterexample"}])
def test_same_query_for_another_atom_or_need_is_distinct_work(research, changed):
    db, _, _, science, mandate = _science(research)
    first = _decision(db, science, mandate)
    second = _decision(db, science, mandate, **changed)
    original = science.admit(first, _job(db, "first-target"))
    another = science.admit(second, _job(db, "another-target"))
    assert original["fingerprint"] != another["fingerprint"]
    assert original["strategy_window_id"] == another["strategy_window_id"]


def test_reworded_scope_cannot_reset_same_atom_need_work(research):
    db, _, _, science, mandate = _science(research)
    first = _decision(db, science, mandate)
    science.admit(first, _job(db, "original-target"))
    rewritten = {**first, "parameters": {**first["parameters"], "evidence_target": {
        **first["parameters"]["evidence_target"], "search_scope": "An alternate scope description"}}}
    with pytest.raises(FrameworkError) as error:
        science.admit(rewritten, _job(db, "renamed-target"))
    assert error.value.code == "revision_no_progress"


def test_reviewed_counterevidence_is_new_information_without_closing_support_gap(research):
    db, _, _, science, mandate = _science(research)
    command = _decision(db, science, mandate)
    admission = science.admit(command, _job(db, "first-round"))
    result = _complete(db, command, "first-round", cards=[_card()])
    outcome = science.record_outcome("first-round", command, result)
    assert outcome["research_progress"] == "proposed"
    assert outcome["material_changes"]["evidence_assessment_created"]
    assert len(outcome["material_changes"]["new_assessment_fingerprints"]) == 1
    assert not outcome["resolved_problem_ids"] and not outcome["verified_evidence"]
    assert not result["support_gap_closed"]
    audit = {"verdict": "approve", "progress_assessments": [{"outcome_step_id": "first-round",
        "problem_id": admission["problem_ids"][0], "judgment": "confirmed", "evidence_refs": ["job:first-round"],
        "reason": "The independently reviewed contradiction adds bounded information"}]}
    _job(db, "independent-audit", step="audit-step", kind="policy_audit", result=audit)
    checked = science.apply_audit({**audit, "audit_job_id": "independent-audit"}, "audit-step")
    assert checked["assessments"][0]["verified_progress"]
    assert science._window_progress(admission["strategy_window_id"])["no_progress_streak"] == 0

    repeat = _decision(db, science, mandate, query="alternate query for the same observation")
    science.admit(repeat, _job(db, "duplicate-round"))
    repeated = _complete(db, repeat, "duplicate-round", cards=[_card()])
    observed = science.record_outcome("duplicate-round", repeat, repeated)
    assert repeated["new_fact_count"] == 0
    assert observed["research_progress"] == "none"
    assert not observed["material_changes"]["evidence_assessment_created"]


@pytest.mark.parametrize("failure", ["acquisition_failures", "search_failures"])
def test_provider_or_source_failure_is_technical_pending_not_scientific_stagnation(research, failure):
    db, _, _, science, mandate = _science(research)
    command = _decision(db, science, mandate)
    admission = science.admit(command, _job(db, "unavailable-round"))
    result = _complete(db, command, "unavailable-round", **{failure: [{"code": "resource_unavailable"}]})
    outcome = science.record_outcome("unavailable-round", command, result)
    assert outcome["execution_result"] == "technical_pending"
    assert outcome["research_progress"] == "none"
    assert not outcome["independently_checked"]
    assert science._window_progress(admission["strategy_window_id"])["completed_checked_rounds"] == 0


@pytest.mark.parametrize("cards", [[], [_card(verdict="rejected")], [_card(relation="insufficient")]])
def test_empty_or_unaccepted_relation_is_valid_without_progress(research, cards):
    db, _, _, science, mandate = _science(research)
    command = _decision(db, science, mandate)
    science.admit(command, _job(db, "empty-round"))
    result = _complete(db, command, "empty-round", cards=cards)
    outcome = science.record_outcome("empty-round", command, result)
    assert outcome["execution_result"] == "success"
    assert outcome["research_progress"] == "none"
    assert result["new_fact_count"] == 0


def test_claimed_progress_cannot_borrow_another_actions_saved_facts(research):
    db, _, _, science, mandate = _science(research)
    command = _decision(db, science, mandate)
    science.admit(command, _job(db, "owned-round"))
    result = _complete(db, command, "owned-round", cards=[_card()])
    other = _decision(db, science, mandate, query="a later query")
    science.admit(other, _job(db, "another-action", result=result))
    outcome = science.record_outcome("another-action", other, result)
    assert outcome["research_progress"] == "none"
    assert not outcome["material_changes"]["new_assessment_fingerprints"]


def test_saved_descendant_round_attributes_progress_to_its_parent_action(research):
    db, _, _, science, mandate = _science(research)
    command = _decision(db, science, mandate)
    science.admit(command, _job(db, "policy-dispatch"))
    _job(db, "source-round")
    with db.transaction() as conn:
        conn.execute("UPDATE jobs SET parent_job_id='policy-dispatch' WHERE job_id='source-round'")
    result = _complete(db, command, "source-round", cards=[_card()])
    with db.transaction() as conn:
        conn.execute("UPDATE jobs SET status='done',result=? WHERE job_id='policy-dispatch'", (json.dumps(result),))
    outcome = science.record_outcome("policy-dispatch", command, result)
    assert outcome["research_progress"] == "proposed"
    assert outcome["material_changes"]["action_job_id"] == "policy-dispatch"
