from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.audit import build_audit_packet, compile_audit, record_problem_conditions
from edara.framework.policy.models import AuditDecision, PolicyDecision
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.requirements import applicable, record
from edara.framework.policy.research_observation import snapshot
from tests.framework.test_policy_requirements import audit_source
from tests.framework.test_research_versions import research, idea_request


def observed():
    return {"research": {"topic_contract": {"payload": {"topic": "Generic measurement research", "scope_rq_ids": ["rq-1"],
        "questions": [{"rq_id": "rq-1", "question": "Which measurement distinguishes the explanations?"}]}},
        "artifacts": [{"version_id": "version-A", "artifact_id": "artifact-A", "kind": "idea", "payload": {"title": "Prospective idea"},
                       "requirements": [{"requirement_id": "requirement-A", "text": "Preserve the source limitation."}],
                       "eligibility": {"review_bundle_id": "bundle-A"}}]},
        "problems": [{"problem_id": "problem-A", "text": "Unresolved design contrast"}],
        "evidence": [{"evidence_id": "evidence-A", "claim": "The supplied observation has a limitation."}],
        "outcomes": [{"step_id": "outcome-A", "problem_ids": ["problem-A"], "research_progress": "proposed"}]}


def author():
    return PolicyDecision(action="author_artifact", artifact_kind="idea", target_version="version-A", expected_head="version-A",
                          problem_ids=("problem-A",), evidence_refs=("evidence-A",), reason="Resolve the concrete contrast.",
                          transition="idea_to_method", command_protocol="research/offers-v2")


def test_semantic_audit_preserves_all_four_groups_and_compiles_exact_aliases():
    raw = {"verdict": "approve", "reason": "Proceed with the explicitly bounded contrast.",
           "prerequisites": [{"condition": "current_version", "reference": "v1"}, {"condition": "admitted_evidence", "reference": "e1"}],
           "output_requirements": [{"text": "Preserve the measured contrast.", "deadline": "this_stage"}],
           "carried_limits": [{"text": "Measure external validity before execution.", "deadline": "before_execution"}],
           "progress_assessments": [{"outcome_ref": "o1", "problem_ref": "p1", "judgment": "undetermined",
                                     "evidence_refs": ["e1", "b1"], "reason": "The supplied evidence does not yet establish improvement."}]}
    result = compile_audit(raw, author(), observed())
    assert result.prerequisites[0]["reference"] == "version-A"
    assert result.output_requirements[0]["required_by"] == "idea_to_method"
    assert result.carried_limits[0]["required_by"] == "plan_to_execution"
    assert result.progress_assessments[0]["outcome_step_id"] == "outcome-A"
    assert result.progress_assessments[0]["evidence_refs"] == ["evidence-A", "bundle-A"]
    packet = json.dumps(build_audit_packet(author(), observed()))
    assert '"version-A"' not in packet and '"problem-A"' not in packet and '"evidence-A"' not in packet


@pytest.mark.parametrize("extra", [{"unknown": "must not vanish"}, {"reason": "x" * 2001}])
def test_audit_does_not_drop_unknown_fields_or_truncate_reason(extra):
    with pytest.raises(ValueError):
        AuditDecision.model_validate({"verdict": "approve", "reason": "Explicit reason", **extra})
    with pytest.raises(ValueError):
        compile_audit({"verdict": "approve", "reason": "Explicit reason", **extra}, author(), observed())


def test_audit_does_not_guess_identity_prefix_or_rewrite_bad_deadlines():
    with pytest.raises(FrameworkError) as failure:
        compile_audit({"verdict": "approve", "reason": "Use the current version.",
                       "prerequisites": [{"condition": "eligible", "reference": "rv-looked-plausible"}]}, author(), observed())
    assert failure.value.code == "audit_reference_invalid"
    with pytest.raises(ValueError):
        compile_audit({"verdict": "approve", "reason": "Preserve the real condition.",
                       "output_requirements": [{"text": "Keep the limitation.", "required_by": "idea_authored"}]}, author(), observed())
    with pytest.raises(FrameworkError) as failure:
        compile_audit({"verdict": "approve", "reason": "Carry a later obligation.",
                       "carried_limits": [{"text": "This is due immediately.", "deadline": "this_stage"}]}, author(), observed())
    assert failure.value.code == "audit_deadline_invalid"


def test_nonartifact_condition_stays_problem_scoped_without_idea_gate(tmp_path):
    decision = PolicyDecision(action="seek_evidence", reason="Read a source to resolve the question.", problem_ids=("problem-A",))
    audit = compile_audit({"verdict": "approve", "reason": "Bound the source reading.",
                           "output_requirements": [{"text": "Report whether the original source supports the proposed link."}]}, decision, observed())
    assert audit.output_requirements[0]["target_type"] == "problem"
    assert audit.output_requirements[0]["deadline"] == "action_completion"
    assert "required_by" not in audit.output_requirements[0]
    dispatcher = Dispatcher(tmp_path)
    dispatcher.set_execution_context({"source": "test", "actor": "fixture", "policy_step_id": "step"}, decision, audit.model_dump(mode="json"))
    assert dispatcher.requirements == []


def test_problem_conditions_reuse_existing_problem_storage_without_mutating_artifact(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    _, source = audit_source(db, version)
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (source["step_id"],)))
    view = snapshot(db.conn, budget_microusd=100000)
    problem = next(item for item in view["problems"] if item["family_id"] == "topic")
    decision = PolicyDecision(action="seek_evidence", reason="Read a source to answer the question.", problem_ids=(problem["problem_id"],))
    audit = compile_audit({"verdict": "approve", "reason": "Preserve the unanswered limitation.",
                           "output_requirements": [{"text": "Report the applicability limits of the retrieved source."}]}, decision, view)
    payload = {"step_id": source["step_id"], "policy_run_id": step["policy_run_id"], "decision": decision.model_dump(mode="json"), "observation": view}
    db.execute("UPDATE jobs SET payload=?,result=? WHERE job_id=?", (json.dumps(payload), audit.model_dump_json(), step["audit_job_id"]))
    db.execute("UPDATE policy_steps SET decision_json=?,audit_json=? WHERE step_id=?", (decision.model_dump_json(), audit.model_dump_json(), source["step_id"]))
    db.conn.commit()
    before = db.fetchone("SELECT COUNT(*) n FROM policy_science_problems")["n"]
    ids = record_problem_conditions(db.conn, audit, step_id=source["step_id"], job_id=source["job_id"])
    assert ids and db.fetchone("SELECT COUNT(*) n FROM policy_science_problems")["n"] == before + 1
    assert record_problem_conditions(db.conn, audit, step_id=source["step_id"], job_id=source["job_id"]) == ids
    assert applicable(db.conn, version) == [] and service.get_version(version["version_id"])["requirements"] == []


@pytest.mark.parametrize("protocol", ["semantic-policy-audit/v1", "semantic-policy-audit/v2", "semantic-policy-audit/v3", "semantic-policy-audit/v4"])
def test_live_requirement_receipt_replays_raw_to_same_compiled_audit(research, monkeypatch, protocol):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.model import PolicyModel
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    _, source = audit_source(db, version)
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (source["step_id"],)))
    decision = PolicyDecision.model_validate_json(step["decision_json"])
    view = snapshot(db.conn, budget_microusd=100000)
    raw = {"verdict": "approve", "reason": "Retain the explicitly observed limitation.",
           "output_requirements": [{"text": "Keep the proposed claim within the measured conditions.", "target_ref": "action_output", "deadline": "this_stage"}]}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-policy-audit-fixture")
    async def send(prepared, profile):
        return _raw(prepared, content=json.dumps(raw))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100000, config={"mode": "live", "audit_profile": _profile().model_dump(mode="json")}) as execution:
        runtime = RuntimeService(db.conn)
        for identity in (source["job_id"], step["audit_job_id"]):
            runtime.bind_job(identity, execution["execution_id"])
        db.execute("UPDATE policy_runs SET mode='live',execution_id=? WHERE policy_run_id=?", (execution["execution_id"], step["policy_run_id"]))
        db.conn.commit()
        model = PolicyModel(LiveModelClient(db, _profile(), budget_microusd=100000))
        audit = model.audit(decision, {**view, "audit_protocol": protocol}, job_id=step["audit_job_id"])
        assert model.last_audit_raw == raw
        payload = {"step_id": source["step_id"], "policy_run_id": step["policy_run_id"], "decision": decision.model_dump(mode="json"), "observation": view}
        if protocol != "semantic-policy-audit/v1":
            payload["audit_protocol"] = protocol
        db.execute("UPDATE jobs SET payload=?,result=?,status='done' WHERE job_id=?", (json.dumps(payload), audit.model_dump_json(), step["audit_job_id"]))
        db.execute("UPDATE policy_steps SET audit_json=? WHERE step_id=?", (audit.model_dump_json(), source["step_id"]))
        db.conn.commit()
        dispatcher = Dispatcher(db.path.parent)
        dispatcher.set_execution_context({"source": "test", "actor": "fixture", "policy_step_id": source["step_id"]}, decision, audit.model_dump(mode="json"))
        assert record(db.conn, dispatcher.requirements, **source)
        corrupt = audit.model_dump(mode="json")
        corrupt["output_requirements"][0]["text"] = "The author silently substituted another obligation."
        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(corrupt), step["audit_job_id"]))
        db.execute("UPDATE policy_steps SET audit_json=? WHERE step_id=?", (json.dumps(corrupt), source["step_id"]))
        db.conn.commit()
        with pytest.raises(FrameworkError) as failure:
            record(db.conn, dispatcher.requirements, **source)
        assert failure.value.code == "audit_requirement_receipt_missing"


def test_actual_science_family_outcome_is_visible_and_compilable_without_top_level_copy(research):
    from tests.framework.test_policy_science import _science, _job
    from edara.framework.policy.offers import reference_catalog
    db, service, contract, science, mandate = _science(research)
    science.sync_families()
    problem = next(item for item in science.observation()["problems"] if item["family_id"] == "topic")
    investment = {"action": "author_artifact", "artifact_kind": "idea", "mandate_version": mandate["version_id"],
                  "evidence_refs": ["e1"], "problem_ids": [problem["problem_id"]],
                  "proposed_change": "Form an explicit falsifiable contrast from the admitted observations"}
    science.admit(investment, _job(db, "actual-author-outcome"))
    version = service.create_version(idea_request(contract))
    science.record_outcome("actual-author-outcome", investment, {"status": "done", "version_id": version["version_id"]})
    view = snapshot(db.conn, budget_microusd=100000)
    assert any(outcome["step_id"] == "actual-author-outcome" for family in view["families"] for outcome in family["outcomes"])
    catalog = reference_catalog(view)
    alias = lambda kind, identity: next(key for key, item in catalog.items() if item["kind"] == kind and item["id"] == identity)
    outcome_ref = alias("outcome", "actual-author-outcome")
    decision = PolicyDecision(action="inspect", target=version["version_id"], reason="Evaluate the recorded scientific work.")
    packet = build_audit_packet(decision, view)
    assert packet["references"][outcome_ref]["material"]["execution_result"] == "success"
    raw = {"verdict": "approve", "reason": "The recorded outcome remains scientifically unresolved.",
           "progress_assessments": [{"outcome_ref": outcome_ref, "problem_ref": alias("problem", problem["problem_id"]),
                                     "judgment": "undetermined", "evidence_refs": [alias("evidence", "e1")],
                                     "reason": "The supplied source does not verify the new prediction."}]}
    assert compile_audit(raw, decision, view).progress_assessments[0]["outcome_step_id"] == "actual-author-outcome"


def test_first_review_audit_requirement_blocks_old_version_before_any_review_send(research):
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.offers import OfferSelection, offers_from_view, compile_selection
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_research_versions import approve
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    _, source = audit_source(db, original)
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (source["step_id"],)))
    view = snapshot(db.conn, budget_microusd=100000)
    offer = next(item for item in offers_from_view(view) if item.action == "review_version" and item.target_version == original["version_id"])
    assert offer.artifact_kind is None and offer.transition is None
    decision = compile_selection(offer, OfferSelection(offer_id=offer.offer_id, reason="Review the unreviewed candidate with its real limits.",
        research_task={"purpose": "Test whether the claim respects the observed boundary."}))
    audit = compile_audit({"verdict": "approve", "reason": "The exact design needs this additional bound.",
        "output_requirements": [{"text": "Bind the claim to the observed boundary before advancing.", "target_ref": "v1", "deadline": "this_stage"}]}, decision, view)
    with execution_scope(db, kind="test", config={"mode": "fake"}, budget_microusd=100000) as execution:
        runtime = RuntimeService(db.conn)
        for identity in (source["job_id"], step["audit_job_id"]):
            runtime.bind_job(identity, execution["execution_id"])
        db.execute("UPDATE policy_runs SET execution_id=? WHERE policy_run_id=?", (execution["execution_id"], step["policy_run_id"]))
        db.execute("UPDATE jobs SET payload=?,result=?,status='done' WHERE job_id=?", (
            json.dumps({"step_id": source["step_id"], "policy_run_id": step["policy_run_id"], "decision": decision.model_dump(mode="json"), "observation": view}), audit.model_dump_json(), step["audit_job_id"]))
        db.execute("UPDATE policy_steps SET action='review_version',decision_json=?,audit_json=? WHERE step_id=?", (decision.model_dump_json(), audit.model_dump_json(), source["step_id"]))
        db.conn.commit()
        dispatcher = Dispatcher(db.path.parent, reviewers=fake_reviewers(db))
        dispatcher.set_execution_context({"source": "test", "actor": "fixture", "policy_step_id": source["step_id"], "policy_run_id": step["policy_run_id"]}, decision, audit.model_dump(mode="json"))
        assert dispatcher.requirements[0]["required_by"] == "idea_to_method"
        with job_scope(db, source["job_id"]), pytest.raises(FrameworkError) as failure:
            ResearchActions(dispatcher, db).dispatch(decision)
        assert failure.value.code == "audit_requirements_unbound"
        assert service.eligibility(original["version_id"])["qualification"] == "stale"
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    revised = service.create_version(idea_request(contract, head=original["version_id"], key="bind-first-review-condition").model_copy(
        update={"requirements": tuple(applicable(db.conn, original))}))
    assert service.eligibility(revised["version_id"])["qualification"] == "undetermined"
    assert approve(db, service, revised)["qualification"] == "eligible"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 3
    assert service.get_version(original["version_id"])["requirements"] == []
