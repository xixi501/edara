"""Recover actual R3 command receipts without another scientific opportunity."""
from __future__ import annotations

import json

import pytest

from edara.framework.execution.service import RuntimeService
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, PacketAuthor, TracingDispatcher, choose_design_action,
    decision_for, run_policy, seed_design_problems,
)
from tests.framework.test_research_recovery import FixtureCrash
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def _author_admissions(db):
    return [json.loads(row["data_json"]) for row in db.fetchall("SELECT data_json FROM policy_science_admissions")
            if json.loads(row["data_json"])["decision"]["action"] == "author_artifact"]


def _resume(db, loop, *, key):
    runtime = RuntimeService(db.conn)
    paused = runtime.get_execution(loop.execution_id)
    assert paused["status"] == "paused"
    runtime.control(loop.execution_id, "resume", expected_control_revision=paused["control_revision"],
                    idempotency_key=key, reason="Recover only the already committed local action receipt.")


def _resume_loop(db, loop, policy):
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                        audit_model=policy, max_steps=1, budget_microusd=100_000,
                        run_id=loop.run_id, execution_id=loop.execution_id).run()
    return result, dispatcher


def _waiting_decision(observation, action):
    assert observation["research"]["topic_contract"]
    evidence = [item["evidence_id"] for item in observation["evidence"]]
    assert evidence
    if action == "conclude":
        return decision_for(observation, action, evidence_refs=evidence, parameters={
            "status": "inconclusive", "scope": "The observed fixture evidence supports no empirical conclusion.",
            "alternatives": ["Continue evidence acquisition under an explicit later decision."],
            "limitations": ["No experiment has been executed."],
            "open_questions": ["Whether the source-grounded contrast generalizes remains unresolved."],
            "reopen_conditions": ["New admitted evidence or an explicit changed research strategy."]})
    return decision_for(observation, action, evidence_refs=evidence, parameters={
        "status": "needs_user_decision", "question": "Which of the observed research questions should receive priority?",
        "options": [q["question"] for q in observation["research"]["topic_contract"]["payload"]["questions"]],
        "independent_work_remaining": False})


def test_missing_method_author_does_not_spend_scientific_admission_and_new_run_can_proceed(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    science = seed_design_problems(db, scientific, contract, idea)
    policy = ObservingPolicy(choose_design_action)
    first, missing_dispatcher = run_policy(db, policy, steps=1)
    assert first["status"] == "needs_resources"
    assert [item["action"] for item in missing_dispatcher.dispatched] == ["author_artifact"]
    assert missing_dispatcher.dispatched[0]["artifact_kind"] == "method"
    assert _author_admissions(db) == []
    assert not [v for v in scientific.snapshot()["artifacts"] if v["kind"] == "method"]
    request = science.observation()["requests"][0]
    assert request["status"] == "needs_resources" and not request["answered"]
    runtime = RuntimeService(db.conn)
    before_budget = runtime.budget()
    before_grants = db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"]
    answered = science.respond(request["request_id"], expected_mandate_version=request["expected_mandate_version"],
                               idempotency_key="fixture-answer-missing-author", answer="The next fixture run has an explicit method author.")
    assert answered["budget_granted"] is False
    assert runtime.budget() == before_budget
    author = PacketAuthor(db)
    second, configured_dispatcher = run_policy(db, policy, steps=1, p2_clients={"method": author})
    assert second["run_id"] != first["run_id"] and second["status"] == "paused"
    assert [item["action"] for item in configured_dispatcher.dispatched] == ["author_artifact"]
    for field in ("artifact_kind", "parent_versions", "family_id", "problem_ids", "evidence_refs", "proposed_change", "strategy"):
        assert configured_dispatcher.dispatched[0][field] == missing_dispatcher.dispatched[0][field]
    assert len(author.requests) == 1 and len(_author_admissions(db)) == 1
    method = next(v for v in scientific.snapshot()["artifacts"] if v["kind"] == "method")
    assert [parent["version_id"] for parent in method["dependencies"]] == [idea["version_id"]]
    assert scientific.eligibility(method["version_id"])["qualification"] == "undetermined"
    assert db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"] == before_grants
    assert runtime.budget()["limit_microusd"] == before_budget["limit_microusd"]


@pytest.mark.parametrize("action,table,suffix,expected_status", [
    ("conclude", "policy_science_conclusions", ":conclusion", "inconclusive"),
    ("request_user_input", "policy_science_requests", ":user-input", "needs_user_decision"),
])
def test_scientific_command_commit_crash_recovers_without_model_or_dispatch(research, monkeypatch, action, table, suffix, expected_status):
    db, _, _ = research
    policy = ObservingPolicy(lambda observation: _waiting_decision(observation, action))
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=1, budget_microusd=100_000)
    method = "conclude" if action == "conclude" else "request_user_input"
    original = getattr(PolicyScienceService, method)
    def interrupt_after_command(service, *args, **kwargs):
        receipt = original(service, *args, **kwargs)
        assert receipt["status"] == expected_status
        assert service.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        raise FixtureCrash("The science command committed before its child job could finish.")
    with monkeypatch.context() as interrupt:
        interrupt.setattr(PolicyScienceService, method, interrupt_after_command)
        with pytest.raises(FixtureCrash):
            loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    child = dict(db.fetchone("SELECT * FROM jobs WHERE parent_job_id=? AND kind=?",
                            (step["action_job_id"], "policy_" + action)))
    assert child["status"] == "blocked" and child["result"] is None
    saved = json.loads(db.fetchone("SELECT result_json FROM policy_science_commands WHERE idempotency_key=?",
                                  (child["job_id"] + suffix,))["result_json"])
    assert saved["job_id"] == child["job_id"] and saved["status"] == expected_status
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_outcomes")["n"] == 0
    calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    grants = db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"]
    _resume(db, loop, key="recover-atomic-" + action)
    result, resumed_dispatcher = _resume_loop(db, loop, policy)
    assert result["status"] == expected_status and not resumed_dispatcher.dispatched
    assert len(policy.observations) == 1
    # A v2 question has no implicit evidence investment or selection authority.
    assert len(policy.audited) == (1 if action == "conclude" else 0)
    assert [item["action"] for item in dispatcher.dispatched] == [action]
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
    assert db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"] == grants
    assert db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"] == 1
    final = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
    assert final["status"] == "done_recovered"
    final_result = json.loads(final["result_json"])
    assert {key: value for key, value in final_result.items() if key != "outcome"} == saved
    for key in ("observation_json", "decision_json", "audit_json", "decision_job_id", "audit_job_id", "action_job_id"):
        assert final[key] == step[key]
    assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (child["job_id"],))["status"] == "done"


def test_completed_conclusion_step_recovers_before_root_finish_without_buying_it_again(research, monkeypatch):
    db, _, _ = research
    policy = ObservingPolicy(lambda observation: _waiting_decision(observation, "conclude"))
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=1, budget_microusd=100_000)
    original = RuntimeService.finish
    def interrupt_before_root_finish(runtime, execution_id, status="completed", result=None, error=None):
        if execution_id == loop.execution_id and status == "completed" and (result or {}).get("status") == "inconclusive":
            step = runtime.conn.execute("SELECT status FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)).fetchone()
            assert step[0] == "done"
            raise FixtureCrash("The conclusion step committed before the root execution finish.")
        return original(runtime, execution_id, status, result=result, error=error)
    with monkeypatch.context() as interrupt:
        interrupt.setattr(RuntimeService, "finish", interrupt_before_root_finish)
        with pytest.raises(FixtureCrash):
            loop.run()
    before = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    assert before["status"] == "done"
    report = json.loads(before["result_json"])
    assert report["status"] == "inconclusive" and report["empirically_validated"] is False
    counts = {table: db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"] for table in
              ("calls", "policy_science_commands", "policy_science_conclusions", "policy_science_outcomes")}
    _resume(db, loop, key="resume-after-conclusion-step")
    result, resumed_dispatcher = _resume_loop(db, loop, policy)
    assert result["status"] == "inconclusive" and not resumed_dispatcher.dispatched
    assert len(policy.observations) == len(policy.audited) == 1
    assert dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (before["step_id"],))) == before
    for table, count in counts.items():
        assert db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"] == count
    assert RuntimeService(db.conn).get_execution(loop.execution_id)["status"] == "completed"


def test_live_namespace_dry_run_does_not_exchange_historical_fake_qualification(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    before = {table: [dict(row) for row in db.fetchall(f"SELECT * FROM {table} ORDER BY rowid")]
              for table in ("calls", "research_review_attempts", "research_review_bundles", "research_selection")}
    def choose(observation):
        candidate = next(item for item in observation["candidates"] if item["version_id"] == idea["version_id"])
        assert candidate["eligibility"]["qualification"] == "undetermined"
        assert {item["code"] for item in candidate["eligibility"]["blocking_reasons"]} == {"mode_mismatch"}
        return decision_for(observation, "inspect", target=candidate)
    policy = ObservingPolicy(choose)
    dispatcher = TracingDispatcher(db.path.parent, mode="live")
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", execute=False,
                        audit_model=policy, max_steps=1, budget_microusd=100_000).run()
    assert result["status"] == "dry_run" and not dispatcher.dispatched
    assert len(policy.observations) == 1 and not policy.audited
    assert db.meta_get("research_mode") == "live"
    assert scientific.eligibility(idea["version_id"])["qualification"] == "undetermined"
    for table, records in before.items():
        assert [dict(row) for row in db.fetchall(f"SELECT * FROM {table} ORDER BY rowid")] == records


def test_saved_author_raw_before_version_commit_resumes_without_another_model_send(research, monkeypatch):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.research.service import ResearchService
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile

    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    seed_design_problems(db, scientific, contract, idea)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    author = LiveModelClient(db, profile, budget_microusd=100_000, phase="p2")
    sent, packets = [], []
    async def send(prepared, configured):
        sent.append(prepared.request_fingerprint)
        packet = json.loads(prepared.body["messages"][-1]["content"])
        packets.append(packet)
        assert packet["upstream"][0]["version_id"] == idea["version_id"]
        assert packet["upstream"][0]["kind"] == "idea"
        response = PacketAuthor(db).response(packet)
        return _raw(prepared, content=json.dumps(response))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    def choose(observation):
        decision = choose_design_action(observation)
        assert decision.action == "author_artifact" and decision.artifact_kind == "method"
        return decision.model_copy(update={"budget_microusd": 50_000})
    policy = ObservingPolicy(choose)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=1, budget_microusd=100_000,
                     config={"fixture_author_model_config": profile.model_dump(mode="json")})
    original = ResearchService.create_version
    def crash_before_version(service, request):
        value = request.model_dump(mode="json") if hasattr(request, "model_dump") else request
        if value["kind"] == "method":
            assert service.conn.execute("SELECT COUNT(*) FROM execution_raw_responses").fetchone()[0] == 1
            assert service.conn.execute("SELECT COUNT(*) FROM research_versions WHERE kind='method'").fetchone()[0] == 0
            raise FixtureCrash("Author raw is saved, but no scientific version or command receipt has committed.")
        return original(service, request)
    with monkeypatch.context() as interrupt:
        interrupt.setattr(ResearchService, "create_version", crash_before_version)
        with pytest.raises(FixtureCrash):
            loop.run()
    assert len(sent) == len(packets) == 1 and len(_author_admissions(db)) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    child = dict(db.fetchone("SELECT * FROM jobs WHERE parent_job_id=? AND kind='policy_author_method'", (step["action_job_id"],)))
    assert child["status"] == "blocked"
    assert not db.fetchone("SELECT 1 FROM research_commands WHERE idempotency_key=?", (child["job_id"] + ":version",))
    raw_before = dict(db.fetchone("SELECT * FROM execution_raw_responses"))
    call_count = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    before_budget = RuntimeService(db.conn).budget()
    assert before_budget["settled_cost_microusd"] > 0 and before_budget["outstanding_hold_microusd"] == 0
    _resume(db, loop, key="resume-saved-author-raw")
    resumed_dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    result = PolicyLoop(db.path.parent, policy, resumed_dispatcher, mode="fake", execute=True,
                        audit_model=policy, max_steps=1, budget_microusd=100_000,
                        run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert result["status"] == "paused"
    assert [item["action"] for item in resumed_dispatcher.dispatched] == ["author_artifact"]
    assert len(sent) == len(packets) == 1
    assert len(policy.observations) == len(policy.audited) == 1
    assert len(_author_admissions(db)) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == call_count
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses")) == raw_before
    assert RuntimeService(db.conn).budget() == before_budget
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE parent_job_id=? AND kind='policy_author_method'", (step["action_job_id"],))["n"] == 1
    final = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],)))
    assert final["status"] == "done"
    for field in ("decision_job_id", "audit_job_id", "action_job_id", "observation_json", "decision_json", "audit_json"):
        assert final[field] == step[field]


@pytest.mark.parametrize("refusal", ["revision_no_progress", "strategy_stagnant", "scientific_cap_exhausted"])
def test_scientific_admission_refusal_records_not_executed_and_policy_observes_again(research, refusal):
    from edara.framework.research.fake import FakeStageClient, fake_reviewers

    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea, overrides={"rq:rq-1": "partial"})
    science = seed_design_problems(db, scientific, contract, idea)
    family = science.family_for(idea["version_id"])
    problem_id = science.register_problem(family, {"criterion": "rq:rq-1", "stage": "idea",
                                                  "rq_id": "rq-1", "required_action": "author_artifact"})
    if refusal != "revision_no_progress":
        mandate = science.mandate()
        request = science.request_user_input({"status": "needs_user_decision",
            "question": "Apply the explicitly chosen bounded fixture policy?", "reason": "Exercise real scientific admission boundaries.",
            "expected_mandate_version": mandate["version_id"], "idempotency_key": "fixture-boundary-question"})
        changes = {"stagnation_limit": 1} if refusal == "strategy_stagnant" else {"scientific_caps": {family: 0}}
        science.respond(request["request_id"], expected_mandate_version=mandate["version_id"],
                        idempotency_key="fixture-boundary-answer", answer={"mandate_changes": changes})
    class TitleOnlyAuthor(FakeStageClient):
        def response(self, packet):
            # R1 must bind a new title, but renaming alone is no scientific progress.
            return {**packet["target"], "title": packet["target"]["title"] + " clarified"}

    author = TitleOnlyAuthor(db)

    def choose(observation):
        rejected = [json.loads(item.get("result_json") or "{}") for item in observation["recent_steps"]
                    if item.get("result_json")]
        if any(result.get("status") == "not_executed" for result in rejected):
            assert any(result.get("code") == refusal for result in rejected)
            evidence = next(item for item in observation["evidence"] if item["evidence_id"] == "e1")
            return decision_for(observation, "inspect", target=evidence["evidence_id"])
        target = next(item for item in observation["candidates"] if item["artifact_id"] == idea["artifact_id"])
        problem = next(item for item in observation["problems"] if item["problem_id"] == problem_id)
        common = {"family_id": family, "problem_ids": [problem["problem_id"]],
                  "strategy": {"kind": "clarify_existing_material", "mechanism": "Clarify presentation while retaining the same evidence, contrast and unresolved requirement."}}
        if refusal == "strategy_stagnant" and target["eligibility"].get("review_bundle_id") is None:
            return decision_for(observation, "review_version", target=target, **common)
        return decision_for(observation, "author_artifact", target=target, artifact_kind="idea", **common,
                            proposed_change="Clarify the title without changing the material evidence or declared scientific contrast.")
    policy = ObservingPolicy(choose)
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    steps = {"scientific_cap_exhausted": 2, "revision_no_progress": 3, "strategy_stagnant": 4}[refusal]
    result, dispatcher = run_policy(db, policy, steps=steps,
                                    p2_clients={"idea": author},
                                    reviewers=fake_reviewers(db, overrides={"rq:rq-1": "partial"}))
    assert result["status"] == "paused", result
    expected = {"scientific_cap_exhausted": ["author_artifact", "inspect"],
                "revision_no_progress": ["author_artifact", "author_artifact", "inspect"],
                "strategy_stagnant": ["author_artifact", "review_version", "author_artifact", "inspect"]}[refusal]
    assert [item["action"] for item in dispatcher.dispatched] == expected
    recorded = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? ORDER BY step", (result["run_id"],))]
    refused = next(item for item in recorded if json.loads(item["result_json"] or "{}").get("status") == "not_executed")
    feedback = json.loads(refused["result_json"])
    assert feedback["code"] == refusal
    assert feedback["outcome"]["execution_result"] == "not_executed"
    assert feedback["outcome"]["scientific_admission"] is None and feedback["outcome"]["research_progress"] == "none"
    assert not db.fetchone("SELECT 1 FROM policy_science_admissions WHERE job_id=?", (refused["action_job_id"],))
    assert not db.fetchone("SELECT 1 FROM policy_science_outcomes WHERE step_id=?", (refused["step_id"],))
    assert json.loads(recorded[-1]["result_json"])["evidence"]["evidence_id"] == "e1"
    assert len(policy.observations) == steps
    expected_calls = {"scientific_cap_exhausted": 0, "revision_no_progress": 1, "strategy_stagnant": 4}[refusal]
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before + expected_calls
    assert len(author.requests) == (0 if refusal == "scientific_cap_exhausted" else 1)
    assert scientific.current_selection() is None


@pytest.mark.parametrize("crash_after_rejection", [False, True])
def test_audit_rejection_is_feedback_and_resume_does_not_purchase_it_again(research, monkeypatch, crash_after_rejection):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.models import AuditDecision
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile

    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    audit_client = LiveModelClient(db, profile, budget_microusd=100_000, phase="policy_audit")
    sent = []
    async def send(prepared, configured):
        request = json.loads(prepared.body["messages"][-1]["content"])
        assert request["decision"]["action"] == "review_version"
        assert request["decision"]["target_version"] == request["observation"]["candidates"][0]["version_id"]
        sent.append(prepared.request_fingerprint)
        return _raw(prepared, content=json.dumps({"verdict": "reject", "risk": "medium",
            "reason": "Inspect the admitted source before investing in this stage review."}))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    def choose(observation):
        rejected = [item for item in observation["recent_steps"] if item["status"] == "audit_reject"]
        if rejected:
            feedback = json.loads(rejected[0]["result_json"])
            assert feedback["code"] == "audit_reject" and feedback["status"] == "not_executed"
            evidence = next(item for item in observation["evidence"] if item["evidence_id"] == "e1")
            return decision_for(observation, "inspect", target=evidence["evidence_id"])
        target = next(item for item in observation["candidates"] if item["artifact_id"] == idea["artifact_id"])
        return decision_for(observation, "review_version", target=target)
    def audit(decision, observation, job_id):
        from edara.framework.execution.output_contract import OutputContract
        value = audit_client.complete_json("Audit the observed proposed research action.",
            json.dumps({"decision": decision.model_dump(mode="json"), "observation": observation}),
            job_id=job_id, kind="policy_audit", output_contract=OutputContract(
                role="fixture_audit", schema=AuditDecision.model_json_schema(), semantic_validator="fixture-audit/v1"))
        return AuditDecision.model_validate(value)
    policy = ObservingPolicy(choose, audit=audit)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=2, budget_microusd=100_000,
                     config={"fixture_audit_model_config": profile.model_dump(mode="json")})
    if crash_after_rejection:
        original_update = PolicyLoop._update_step
        def interrupt_after_reject(self, step_id, **values):
            original_update(self, step_id, **values)
            if self.run_id == loop.run_id and values.get("status") == "audit_reject":
                raise FixtureCrash("The rejected audit feedback committed before the next observation.")
        with monkeypatch.context() as interrupt:
            interrupt.setattr(PolicyLoop, "_update_step", interrupt_after_reject)
            with pytest.raises(FixtureCrash):
                loop.run()
        assert not dispatcher.dispatched and len(sent) == 1
        rejected_before = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=0", (loop.run_id,)))
        assert rejected_before["status"] == "audit_reject"
        _resume(db, loop, key="resume-rejected-audit-feedback")
        dispatcher = TracingDispatcher(db.path.parent, mode="fake")
        result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                            audit_model=policy, max_steps=1, budget_microusd=100_000,
                            run_id=loop.run_id, execution_id=loop.execution_id).run()
        assert dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (rejected_before["step_id"],))) == rejected_before
    else:
        result = loop.run()
    assert result["status"] == "paused"
    assert [item["action"] for item in dispatcher.dispatched] == ["inspect"]
    assert len(policy.observations) == 2 and len(policy.audited) == 1 and len(sent) == 1
    steps = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? ORDER BY step", (loop.run_id,))]
    assert len(steps) == 2 and steps[0]["status"] == "audit_reject" and steps[0]["action_job_id"] is None
    assert steps[0]["cost_microusd"] > 0
    assert json.loads(steps[1]["result_json"])["evidence"]["evidence_id"] == "e1"
    assert not db.fetchone("SELECT 1 FROM policy_science_admissions WHERE step_id=?", (steps[0]["step_id"],))
    assert not db.fetchone("SELECT 1 FROM policy_science_outcomes WHERE step_id=?", (steps[0]["step_id"],))
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    assert scientific.eligibility(idea["version_id"])["qualification"] == "undetermined"
    assert not db.fetchone("SELECT 1 FROM policy_checkpoints WHERE policy_run_id=?", (loop.run_id,))
    runtime = RuntimeService(db.conn)
    paused = runtime.get_execution(loop.execution_id)
    assert paused["status"] == "paused" and paused["desired_control"] == "pause"
    assert db.fetchone("SELECT COUNT(*) n FROM execution_control_events WHERE execution_id=? AND action='pause'",
                       (loop.execution_id,))["n"] == 1
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"] == 1
