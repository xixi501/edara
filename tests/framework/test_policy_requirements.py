from __future__ import annotations

import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import now
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import offers_from_view, compile_selection
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.requirements import applicable, initialize, missing, record
from tests.framework.test_research_versions import research, idea_request, approve
from tests.framework.test_policy_research_loop import decision_for, selection_for


def audit_source(db, version, *, required_by="idea_to_method", verdict="approve", suffix="1"):
    ensure_schema(db)
    initialize(db.conn)
    run_id, step_id, audit_job, action_job = (name + suffix for name in ("policy-", "step-", "audit-", "action-"))
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(version["topic_contract_version"])
    science.sync_families()
    view = snapshot(db.conn, budget_microusd=100_000)
    problem = next(item for item in view["problems"] if item.get("family_id") == "topic")
    choice = decision_for(view, "author_artifact", target=version, artifact_kind=version["kind"],
        problem_ids=[problem["problem_id"]], proposed_change="Preserve the declared limitation while revising the prospective design.",
        reason="Revise only while retaining the independently required limitation.")
    offers = offers_from_view(view)
    selection = selection_for([item.model_dump(mode="json") for item in offers], choice)
    decision = compile_selection(next(item for item in offers if item.offer_id == selection.offer_id), selection)
    audit = AuditDecision(verdict=verdict, reason="The output must preserve the declared limitation",
                          output_requirements=({"text": "Bound the proposed conclusion to the supplied observations.",
                                                "required_by": required_by},)).model_dump(mode="json")
    decision_json = json.dumps(decision.model_dump(mode="json"))
    with db.transaction() as conn:
        conn.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,config_sha256,status,started_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (run_id, str(db.path.parent), "fake", "explicit-offline-fixture", 1, 0, "fixture", "running", now()))
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (audit_job, "policy", "policy_audit", "policy_audit", "done",
                      json.dumps({"policy_run_id": run_id, "step_id": step_id, "decision": decision.model_dump(mode="json")}),
                      json.dumps(audit), now()))
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                     (action_job, "policy", "policy_author_artifact", "policy_dispatch", "running", decision_json, now()))
        conn.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,audit_json,status,audit_job_id,action_job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (step_id, run_id, 0, step_id, "fixture", "author_artifact", decision_json, json.dumps(audit),
                      "audited", audit_job, action_job, now()))
    dispatcher = Dispatcher(db.path.parent)
    dispatcher.set_execution_context({"source": "test", "actor": "fixture", "policy_step_id": step_id}, decision, audit)
    return dispatcher.requirements, {"artifact_id": version["artifact_id"], "kind": version["kind"],
                                     "job_id": action_job, "step_id": step_id}


def test_approved_output_condition_persists_after_later_step_omits_it(research):
    db, svc, contract = research
    original = svc.create_version(idea_request(contract))
    approve(db, svc, original)
    values, source = audit_source(db, original)
    saved = record(db.conn, values, **source)
    assert saved == applicable(db.conn, original)
    assert missing(db.conn, original)[0]["code"] == "policy_requirement_missing"
    assert svc.eligibility(original["version_id"])["qualification"] == "stale"
    # A later author or selector omitting the old conditions cannot erase them.
    assert record(db.conn, [], **source) == []
    assert missing(db.conn, svc.get_version(original["version_id"]))
    record(db.conn, values, **source)
    assert db.fetchone("SELECT COUNT(*) n FROM policy_artifact_requirements")["n"] == 1
    with pytest.raises(sqlite3.IntegrityError, match="immutable audit output requirement"):
        db.execute("DELETE FROM policy_artifact_requirements")
    db.conn.rollback()


def test_new_version_must_bind_condition_and_receive_independent_review(research):
    db, svc, contract = research
    original = svc.create_version(idea_request(contract))
    approve(db, svc, original)
    values, source = audit_source(db, original)
    record(db.conn, values, **source)
    request = idea_request(contract, head=original["version_id"], key="bind-approved-condition").model_copy(
        update={"requirements": tuple(applicable(db.conn, original))})
    revised = svc.create_version(request)
    assert revised["version_id"] != original["version_id"] and missing(db.conn, revised) == []
    assert svc.eligibility(revised["version_id"])["qualification"] == "undetermined"
    criterion = "requirement:" + values[0]["requirement_id"]
    assert criterion in svc.review_packet(revised["version_id"])["required_criteria"]
    assert approve(db, svc, revised)["qualification"] == "eligible"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 6
    assert svc.get_version(original["version_id"])["requirements"] == []


def test_requirements_do_not_bind_unrelated_sibling(research):
    db, svc, contract = research
    first = svc.create_version(idea_request(contract))
    sibling = svc.create_version(idea_request(contract, artifact="idea-sibling", key="sibling",
        payload={**first["payload"], "title": "An alternative explicit contrast", "prediction": "A different proposed contrast changes the outcome."}))
    values, source = audit_source(db, first)
    record(db.conn, values, **source)
    assert applicable(db.conn, sibling) == [] and missing(db.conn, sibling) == []
    with pytest.raises(FrameworkError) as failure:
        record(db.conn, values, **{**source, "artifact_id": sibling["artifact_id"]})
    assert failure.value.code in {"audit_requirement_target_invalid", "audit_requirement_conflict"}


def test_claimed_closure_or_rewritten_text_cannot_discharge_condition(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    values, source = audit_source(db, version)
    record(db.conn, values, **source)
    asserted = {**version, "status": "accepted", "resolved_requirements": [values[0]["requirement_id"]]}
    assert missing(db.conn, asserted)[0]["code"] == "policy_requirement_missing"
    changed = {**version, "requirements": [{**values[0], "text": "The author declares this condition resolved."}]}
    assert missing(db.conn, changed)[0]["code"] == "policy_requirement_mismatch"
    with pytest.raises(FrameworkError) as failure:
        record(db.conn, changed["requirements"], **source)
    assert failure.value.code == "audit_requirement_not_authorized"


def test_rejected_or_unfinished_audit_cannot_create_requirement(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    values, source = audit_source(db, version, verdict="reject")
    with pytest.raises(FrameworkError) as failure:
        record(db.conn, values, **source)
    assert failure.value.code == "audit_requirement_not_approved"
    db.execute("UPDATE jobs SET status='running' WHERE phase='policy_audit'")
    db.conn.commit()
    with pytest.raises(FrameworkError) as failure:
        record(db.conn, values, **source)
    assert failure.value.code == "audit_requirement_source_invalid"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_artifact_requirements")["n"] == 0


def test_future_limit_is_carried_without_relabeling_it_as_due_now(research):
    db, svc, contract = research
    original = svc.create_version(idea_request(contract))
    values, source = audit_source(db, original, required_by="plan_to_execution")
    record(db.conn, values, **source)
    revised = svc.create_version(idea_request(contract, head=original["version_id"], key="future-limit").model_copy(
        update={"requirements": tuple(applicable(db.conn, original))}))
    packet = svc.review_packet(revised["version_id"])
    assert missing(db.conn, revised) == []
    assert "requirement:" + values[0]["requirement_id"] not in packet["required_criteria"]
    assert packet["carried_limits"] == values
    assert approve(db, svc, revised)["qualification"] == "eligible"


def test_live_audit_without_original_operation_receipt_cannot_bind_conditions(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    values, source = audit_source(db, version)
    db.execute("UPDATE policy_runs SET mode='live'")
    db.conn.commit()
    with pytest.raises(FrameworkError) as failure:
        record(db.conn, values, **source)
    assert failure.value.code == "audit_requirement_receipt_missing"
    assert applicable(db.conn, version) == []


def test_read_paths_do_not_initialize_or_write_legacy_schema():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA query_only=ON")
    version = {"artifact_id": "legacy", "version_id": "legacy-v1", "kind": "idea", "requirements": []}
    try:
        before = conn.total_changes
        assert applicable(conn, version) == [] and missing(conn, version) == []
        assert conn.total_changes == before
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    finally:
        conn.close()


def test_read_paths_are_pure_with_saved_conditions(research):
    db, svc, contract = research
    version = svc.create_version(idea_request(contract))
    values, source = audit_source(db, version)
    record(db.conn, values, **source)
    db.conn.execute("PRAGMA query_only=ON")
    before = db.conn.total_changes
    assert applicable(db.conn, version)[0].text == values[0]["text"]
    assert missing(db.conn, version)
    assert db.conn.total_changes == before
