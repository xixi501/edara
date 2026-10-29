"""Report-level audit conditions use real Policy dispatch and SQLite, without models."""
import copy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.audit import COMPILER, V3_COMPILER, build_audit_packet, compile_audit
from edara.framework.policy.conclusions import proposed_report
from edara.framework.policy.model import audit_system
from edara.framework.policy.research_observation import snapshot
from tests.framework.test_research_versions import research
from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy


def choose(view):
    return decision_for(view, "conclude", parameters={"status": "inconclusive", "scope": "Only the supplied observation and considered design routes.",
        "limitations": ["No empirical result is claimed."], "unresolved": ["The design contrast remains unresolved."],
        "alternatives": ["The remaining independent measurement needs a resource outside the current mandate."],
        "reopen_conditions": ["An authorized independent measurement becomes available."]})


def raw_audit(*, confirmed=False):
    output = {"text": "Disclose that the report does not establish an empirical result.", "target_ref": "action_output", "deadline": "this_stage"}
    if confirmed:
        output["fulfillment"] = {"judgment": "confirmed", "report_refs": ["/limitations/0"],
                                 "reason": "The cited field explicitly excludes an empirical result."}
    return {"verdict": "approve", "reason": "The bounded report retains uncertainty and a concrete reopening condition.",
            "output_requirements": [output], "carried_limits": [{"text": "Validate external applicability before method design.",
                "target_ref": "action_output", "deadline": "before_method"}]}


def auditor(confirmed=False, *, prior=False):
    def audit(decision, view, job):
        raw = raw_audit(confirmed=confirmed)
        if prior:
            raw["output_requirements"] = []
            raw["carried_limits"] = []
            packet = build_audit_packet(decision, view)
            raw["prior_fulfillment"] = {alias: {"judgment": "confirmed", "report_refs": ["/limitations/0"],
                "reason": "The independently inspected report explicitly preserves the original boundary."}
                for alias, item in packet["prior_report_conditions"].items() if item["condition_kind"] == "output"}
        return compile_audit(raw, decision, view)
    return audit


def test_conclude_audit_receives_stage_reading_scope_and_available_design_work(research):
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.models import PolicyDecision
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    view = snapshot(db.conn)
    view["staged_documents"] = [{"document_sha256": "a" * 64, "title": "Unprocessed seed", "exists": True, "parsed": False, "processed": False}]
    view["source_states"] = [{"paper_id": "paper-x", "title": "Partially extracted body", "processed": True, "section_count": 10,
                              "processed_section_ids": ["s1"], "unprocessed_section_ids": ["s2", "s3"]}]
    decision = PolicyDecision(action="conclude", reason="Evaluate this bounded stopping proposal.",
        mandate_version=view["mandate"]["version_id"], parameters=choose(view)["parameters"])
    packet = build_audit_packet(decision, view)
    assert packet["stopping_context"]["target_stage"] == "proposal"
    assert packet["stopping_context"]["available_actions"]
    assert packet["stopping_context"]["unread_uploads"][0]["parsed"] is False
    assert packet["stopping_context"]["source_reading_scope"][0]["extracted_sections"] == 1
    assert packet["proposed_report"]["limitations"] == proposed_report(decision)["limitations"]
    old = build_audit_packet(decision, view, protocol=V3_COMPILER)
    assert "stopping_context" not in old and "proposed_report" not in old
    assert old["reference_rules"]["output_targets"] == {}
    assert audit_system(V3_COMPILER) != audit_system(COMPILER)


def test_approval_or_copying_requirement_text_does_not_publish_an_unverified_report(research):
    db, _, _ = research
    result, _ = run_policy(db, ObservingPolicy(choose, audit=auditor()), steps=1)
    step = dict(db.fetchone("SELECT * FROM policy_steps ORDER BY rowid DESC LIMIT 1"))
    outcome = json.loads(step["result_json"])
    assert outcome["code"] == "conclusion_requirements_open"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    assert result["status"] == "paused"
    requirements = [p for p in snapshot(db.conn)["problems"] if p.get("target_type") == "conclusion"]
    assert {p["condition_kind"] for p in requirements} == {"output", "carried"}
    assert all(p["status"] == "unresolved" for p in requirements)


def test_independent_report_locations_allow_publication_and_preserve_future_limits(research):
    db, _, _ = research
    result, _ = run_policy(db, ObservingPolicy(choose, audit=auditor(True)), steps=1)
    assert result["status"] == "inconclusive"
    saved = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
    assert not saved["empirically_validated"]
    proof = saved["audit_conditions"]
    assert proof["requirements"][0]["status"] == "verified"
    assert proof["requirements"][0]["verification"]["report_refs"] == ["/limitations/0"]
    assert proof["carried_limits"][0]["status"] == "carried"
    assert proof["carried_limits"][0]["text"] == raw_audit()["carried_limits"][0]["text"]
    assert proof["carried_limits"][0]["deadline"] == "before_method"


def test_empty_new_audit_cannot_erase_prior_report_obligations(research):
    db, _, _ = research
    run_policy(db, ObservingPolicy(choose, audit=auditor()), steps=1)
    def empty(decision, view, job):
        packet = build_audit_packet(decision, view)
        assert len(packet["prior_report_conditions"]) == 2
        return compile_audit({"verdict": "approve", "reason": "No new conditions proposed."}, decision, view)
    run_policy(db, ObservingPolicy(choose, audit=empty), steps=1)
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    result, _ = run_policy(db, ObservingPolicy(choose, audit=auditor(prior=True)), steps=1)
    assert result["status"] == "inconclusive"
    saved = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
    assert len(saved["audit_conditions"]["requirements"]) == 1
    assert len(saved["audit_conditions"]["carried_limits"]) == 1


def test_report_edit_after_audit_invalidates_fulfillment(research, monkeypatch):
    from edara.framework.policy.actions import ResearchActions
    db, _, _ = research
    original = ResearchActions._conclude
    def edited(self, decision, job):
        changed = copy.deepcopy(decision)
        changed["parameters"]["limitations"] = ["The report now claims a result."]
        return original(self, changed, job)
    monkeypatch.setattr(ResearchActions, "_conclude", edited)
    run_policy(db, ObservingPolicy(choose, audit=auditor(True)), steps=1)
    step = dict(db.fetchone("SELECT * FROM policy_steps ORDER BY rowid DESC LIMIT 1"))
    assert json.loads(step["result_json"])["code"] == "conclusion_report_changed"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0


@pytest.mark.parametrize("ref", ["/missing", "/limitations/999", "/mandate_version"])
def test_fulfillment_cannot_reference_missing_or_program_only_fields(research, ref):
    db, _, _ = research
    def invalid(decision, view, job):
        raw = raw_audit(confirmed=True)
        raw["output_requirements"][0]["fulfillment"]["report_refs"] = [ref]
        with pytest.raises(FrameworkError) as failure:
            compile_audit(raw, decision, view)
        assert failure.value.code == "audit_report_verification_invalid"
        return compile_audit(raw_audit(), decision, view)
    run_policy(db, ObservingPolicy(choose, audit=invalid), steps=1)
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0


def test_common_cli_recovers_old_report_conditions_without_rebuying_or_completing(research, monkeypatch):
    from contextlib import contextmanager
    from tests.framework.test_conclusion_audit_recovery import capture
    from edara.framework.policy.cli import _parser, _output_recovery
    from edara.framework.execution.operations import OperationService
    with contextmanager(capture.__wrapped__)(research, monkeypatch) as make:
        item = make()
    db = item["db"]
    original = OperationService(db.conn).get(item["operation_id"])
    steps = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps")]
    args = _parser().parse_args(["output-recovery-preview", "--workspace", str(db.path.parent), "--operation", item["operation_id"]])
    changes = db.conn.total_changes
    preview = _output_recovery(args)
    assert preview["status"] == "ready" and preview["conclusion_ready"] is False
    assert db.conn.total_changes == changes
    apply = _parser().parse_args(["output-recover", "--workspace", str(db.path.parent), "--operation", item["operation_id"],
        "--expected-request-hash", original["request_hash"], "--raw-id", original["raw"]["raw_id"], "--idempotency-key", "report-binding-recovery"])
    result = _output_recovery(apply)
    assert result["status"] == "completed"
    assert _output_recovery(apply)["execution_id"] == result["execution_id"]
    after = OperationService(db.conn).get(item["operation_id"])
    for key in ("request", "prepared", "raw", "attempts", "settlements"):
        assert after.get(key) == original.get(key)
    assert [dict(row) for row in db.fetchall("SELECT * FROM policy_steps")] == steps
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    assert len(item["sent"]) == 1


@pytest.mark.parametrize("deadline,allowed", [("before_method", False), ("before_proposal", False), ("before_execution", True)])
def test_design_ready_cannot_defer_an_already_due_carried_obligation(research, deadline, allowed):
    from edara.framework.policy.models import AuditDecision
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_research_versions import idea_request
    from tests.framework.test_policy_research_loop import seed_design_problems, PacketAuthor, choose_design_action
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    seed_design_problems(db, scientific, contract, idea)
    author = PacketAuthor(db)
    def audit(decision, view, job):
        if decision.action != "conclude":
            return AuditDecision(verdict="approve", reason="Proceed with the bounded fixture design action.")
        return compile_audit({"verdict": "approve", "reason": "Preserve the explicit external-validity obligation.",
            "carried_limits": [{"text": "Independently verify applicability at the named stage.",
                                "target_ref": "action_output", "deadline": deadline}]}, decision, view)
    result, _ = run_policy(db, ObservingPolicy(choose_design_action, audit=audit), steps=7,
                          p2_clients={"method": author}, p3_editor=author, reviewers=fake_reviewers(db))
    assert all(item["eligibility"]["qualification"] == "eligible" for item in scientific.snapshot()["artifacts"])
    if allowed:
        assert result["status"] == "design_ready"
    else:
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='conclude'"))
        assert json.loads(step["result_json"])["code"] == "conclusion_requirements_open"
        assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
