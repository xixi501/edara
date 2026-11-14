from __future__ import annotations

import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database
from edara.framework.policy.science import PolicyScienceService, _normalize
from edara.framework.research.service import ResearchService
from edara.framework.research.models import ExecutionContext
from tests.framework.test_research_versions import research, idea_request, approve


def _science(research):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"])
    return db, service, contract, science, mandate


def _job(db, identity, *, step=None, kind="author", result=None):
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (identity, "fixture", kind, "policy", "done" if result is not None else "running",
                json.dumps({"step_id": step or identity}), json.dumps(result) if result is not None else None, "now"))
    db.conn.commit()
    return identity


def _decision(mandate, version, science, *, action="author_artifact", problems=(), label="strategy"):
    return {"action": action, "mandate_version": mandate["version_id"], "target_version": version["version_id"],
            "family_id": science.family_for(version["version_id"]), "problem_ids": list(problems),
            "artifact_kind": "idea", "evidence_refs": ["e1"], "parent_versions": [],
            "strategy": {"kind": "revise_design", "name": label, "mechanism": "Adjust the controlled comparison"},
            "proposed_change": "Revise the scientific contrast", "reason": "Investigate the unresolved criterion"}


def test_science_readonly_views_do_not_initialize_legacy_database(tmp_path):
    db = Database(tmp_path / "research.db")
    before = db.conn.total_changes
    science = PolicyScienceService(db.conn)
    assert science.mandate() is None
    assert science.family_for("old-version") is None
    assert science.observation()["legacy_unbound"]
    assert science.progress()["historical_accounting"] == "legacy_unbound"
    assert db.conn.total_changes == before
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='policy_science_mandates'")
    db.close()


def test_family_and_admission_survive_renaming_manual_edit_and_new_run(research):
    db, service, contract, science, mandate = _science(research)
    first = service.create_version(idea_request(contract))
    renamed = service.create_version(idea_request(contract, artifact="new-label", key="renamed",
        payload={**first["payload"], "title": "A renamed display title"}))
    science.sync_families()
    assert science.family_for(first["version_id"]) == science.family_for(renamed["version_id"])
    decision = _decision(mandate, first, science)
    accepted = science.admit(decision, _job(db, "run-one-job"))
    assert science.admit({**decision, "step_id": "run-one-job"}, "run-one-job") == accepted
    alternate = _decision(mandate, renamed, science, label="new strategy name")
    with pytest.raises(FrameworkError) as duplicate:
        science.admit(alternate, _job(db, "run-two-job"))
    assert duplicate.value.code == "revision_no_progress"
    human = service.create_version(idea_request(contract, head=first["version_id"], key="manual",
        payload={**first["payload"], "prediction": "A human revised the predicted observation."}).model_copy(
            update={"execution_context": ExecutionContext(source="human", actor="user")}))
    science.sync_families()
    assert science.family_for(human["version_id"]) == science.family_for(first["version_id"])
    progress = science.progress(science.family_for(first["version_id"]))
    assert progress["auto_revision_count"] == 1
    assert progress["manual_version_count"] == 1
    assert progress["historical_admission_count"] is None
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("DELETE FROM policy_science_admissions")
    db.conn.rollback()


def test_projection_preserves_scientific_factor_names_and_labels():
    first = {"title": "Display", "experiment": {"factors": [{"name": "allocation", "levels": ["a", "b"]}],
        "conditions": [{"label": "control", "factor_levels": {"allocation": "a"}}]}}
    second = {**first, "experiment": {**first["experiment"], "factors": [{"name": "population", "levels": ["a", "b"]}]}}
    assert _normalize(first, strip={"title"}) != _normalize(second, strip={"title"})
    assert _normalize(first, strip={"title"}) == _normalize({**first, "title": "Renamed"}, strip={"title"})


@pytest.mark.parametrize('action', ['seek_evidence', 'admit_evidence', 'assess_evidence'])
def test_targetless_evidence_action_retains_selected_problem_family(research, action):
    import copy
    db, service, contract, science, mandate = _science(research)
    idea = service.create_version(idea_request(contract))
    science.sync_families()
    family = science.family_for(idea['version_id'])
    problem = science.register_problem(family, {'criterion': 'measurement', 'stage': 'idea'})
    shared = science.register_problem('topic', {'criterion': 'rq:rq-1', 'stage': 'idea'})
    decision = {**_decision(mandate, idea, science, action=action, problems=[problem, shared]),
                'target_version': None, 'family_id': None, 'artifact_kind': None,
                'parameters': {'queries': ['measurement instrument validation'], 'max_results': 4}}
    frozen = copy.deepcopy(decision)
    receipt = science.admit(decision, _job(db, 'targetless-evidence'))
    assert receipt['family_id'] == family
    assert receipt['decision'] == decision == frozen
    assert set(receipt['problem_ids']) == {problem, shared}
    assert science.admit(decision, 'targetless-evidence') == receipt
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 0


@pytest.mark.parametrize('defect', ['mixed_families', 'unknown_problem', 'explicit_topic', 'other_target'])
def test_evidence_problem_family_inference_does_not_relax_ancestry(research, defect):
    db, service, contract, science, mandate = _science(research)
    idea = service.create_version(idea_request(contract))
    other = service.create_version(idea_request(contract, artifact='other', key='other',
        payload={**idea['payload'], 'mechanism': 'A different scientific mechanism.'}))
    science.sync_families()
    family = science.family_for(idea['version_id'])
    other_family = science.family_for(other['version_id'])
    assert family != other_family
    problem = science.register_problem(family, {'criterion': 'measurement', 'stage': 'idea'})
    decision = {**_decision(mandate, idea, science, action='seek_evidence', problems=[problem]),
                'target_version': None, 'family_id': None, 'artifact_kind': None}
    if defect == 'mixed_families':
        decision['problem_ids'].append(science.register_problem(other_family, {'criterion': 'control', 'stage': 'idea'}))
    elif defect == 'unknown_problem':
        decision['problem_ids'].append('problem-missing')
    elif defect == 'explicit_topic':
        decision['family_id'] = 'topic'
    else:
        decision['target_version'] = other['version_id']
    with pytest.raises(FrameworkError) as error:
        science.admit(decision, _job(db, 'conflicting-evidence'))
    assert error.value.code in {'family_conflict', 'problem_unbound'}
    assert not db.fetchone('SELECT 1 FROM policy_science_admissions WHERE job_id=?', ('conflicting-evidence',))


def test_concrete_change_admits_new_work_without_resetting_strategy_window(research):
    db, service, contract, science, mandate = _science(research)
    version = service.create_version(idea_request(contract))
    science.sync_families()
    first = _decision(mandate, version, science)
    receipt = science.admit(first, _job(db, "first-change"))
    second = {**first, "proposed_change": "Keep the contrast but change the observed outcome measurement",
              "strategy": {**first["strategy"], "changes": ["Use the alternate observable"]}}
    another = science.admit(second, _job(db, "second-change"))
    assert another["fingerprint"] != receipt["fingerprint"]
    assert another["strategy_window_id"] == receipt["strategy_window_id"]


def test_core_source_processing_admission_uses_keyword_round_binding(research, monkeypatch):
    db, _, _, science, mandate = _science(research)
    from edara.framework.policy import topic_core
    monkeypatch.setattr('edara.framework.policy.research_tree.check_action', lambda *args, **kwargs: None)
    seen = {}
    def approved_sources(conn, *, round_id=None):
        seen["round_id"] = round_id
        return {'record_id':'core-source-record',
            'review':{'record_id':'core-source-review'},
            'result':{'items':[{'candidate_id':'source-1','role':'core'}]}}
    monkeypatch.setattr(topic_core, 'approved_sources', approved_sources)
    decision = {'action':'organize_evidence', 'mandate_version':mandate['version_id'],
                'parameters':{'core_operation':'process_core_sources', 'round_id':'round-focused'},
                'strategy':{'kind':'organize_evidence', 'name':'Process reviewed sources',
                            'mechanism':'Read the accepted core source set'},
                'proposed_change':'Read the independently reviewed core sources',
                'reason':'Ground the next research step in accepted source material'}
    science.admit(decision, _job(db, 'core-source-admission'))
    assert seen == {'round_id':'round-focused'}


def test_seedless_topic_exposes_actual_rq_problem_for_first_author(research):
    db, service, contract, science, mandate = _science(research)
    science.sync_families()
    view = science.observation()
    assert view["families"] == []
    assert {problem["rq_id"] for problem in view["problems"]} == set(contract["payload"]["scope_rq_ids"])
    first_problem = view["problems"][0]
    assert first_problem["family_id"] == "topic"
    assert first_problem["source_contract_version"] == contract["version_id"]
    decision = {"action": "author_artifact", "artifact_kind": "idea", "mandate_version": mandate["version_id"],
                "evidence_refs": ["e1"], "problem_ids": [first_problem["problem_id"]],
                "proposed_change": "Form a falsifiable hypothesis from admitted source observations"}
    admission = science.admit(decision, _job(db, "first-author"))
    assert admission["problem_ids"] == [first_problem["problem_id"]]
    version = service.create_version(idea_request(contract))
    science.record_outcome("first-author", decision, {"status": "done", "version_id": version["version_id"]})
    family = science.family_for(version["version_id"])
    progress = science.progress(family)
    assert progress["auto_revision_count"] == 1
    assert progress["admissions"][0]["family_id"] == "topic"
    assert progress["admissions"][0]["effective_family_id"] == family
    assert science.progress()["auto_revision_count"] == 1
    assert progress["historical_admission_count"] == 0


def test_new_admitted_content_is_proposed_but_source_alias_is_not_new_progress(research):
    import hashlib
    db, service, contract, science, mandate = _science(research)
    document = db.path.parent / "supplement.md"
    document.write_text("A fixed source whose duplicate evidence does not add scientific content.", encoding="utf-8")
    source_hash = hashlib.sha256(document.read_bytes()).hexdigest()
    (db.path.parent / "topic.json").write_text(json.dumps({"documents": [
        {"path": document.name, "sha256": source_hash}]}), encoding="utf-8")
    science.sync_families()
    problem = science.observation()["problems"][0]["problem_id"]
    decision = {"action": "admit_evidence", "mandate_version": mandate["version_id"], "problem_ids": [problem],
                "parameters": {"source": "uploads", "document_sha256": source_hash},
                "strategy": {"kind": "supplement", "mechanism": "Fill the unresolved evidence need"}}
    science.admit(decision, _job(db, "admit-material"))
    db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
        "SELECT 'e-alias',paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at FROM evidence WHERE evidence_id='e1'")
    db.conn.commit()
    outcome = science.record_outcome("admit-material", decision, {"status": "done", "paper_id": "p"})
    assert outcome["material_changes"]["added_evidence_fingerprints"] == []
    assert outcome["research_progress"] == "none"


def test_independent_audit_can_confirm_new_evidence_relation_not_reason_only(research):
    from edara.framework.research.store import digest
    db, service, contract, science, mandate = _science(research)
    science.sync_families()
    problem = science.observation()["problems"][0]["problem_id"]
    decision = {"action": "assess_evidence", "mandate_version": mandate["version_id"], "problem_ids": [problem],
                "evidence_refs": ["e1"], "strategy": {"kind": "assess", "mechanism": "Check the source against the unresolved question"}}
    admission = science.admit(decision, _job(db, "assessment"))
    result = {"status": "done", "binding": {"contract_version": contract["version_id"], "evidence": {"e1": digest(service._evidence("e1"))}},
              "assessments": [{"problem_id": problem, "verdict": "contradicts", "evidence_refs": ["e1"],
                               "reason": "The controlled source observation contradicts the prediction", "limitations": ["Only the source conditions"]}]}
    db.execute("UPDATE jobs SET status='done',result=? WHERE job_id='assessment'", (json.dumps(result),))
    db.conn.commit()
    outcome = science.record_outcome("assessment", decision, result)
    assert outcome["material_changes"]["evidence_assessment_created"]
    assert not outcome["verified_evidence"]
    audit = {"verdict": "approve", "progress_assessments": [{"outcome_step_id": "assessment", "problem_id": problem,
        "judgment": "confirmed", "evidence_refs": ["job:assessment"], "reason": "Independent inspection confirms a new bounded contradiction"}]}
    _job(db, "audit-job", step="audit-step", kind="policy_audit", result=audit)
    confirmed = science.apply_audit({**audit, "audit_job_id": "audit-job"}, "audit-step")
    assert confirmed["assessments"][0]["verified_progress"]
    assert science._window_progress(admission["strategy_window_id"])["no_progress_streak"] == 0
    new_decision = {**decision, "strategy": {"kind": "assess", "mechanism": "A differently framed inspection"}}
    science.admit(new_decision, _job(db, "assessment-2"))
    rewritten = {**result, "assessments": [{**result["assessments"][0], "reason": "Only the explanation wording changed"}]}
    db.execute("UPDATE jobs SET status='done',result=? WHERE job_id='assessment-2'", (json.dumps(rewritten),))
    db.conn.commit()
    repeated = science.record_outcome("assessment-2", new_decision, rewritten)
    assert not repeated["material_changes"]["evidence_assessment_created"]


@pytest.mark.parametrize("valid_source", [True, False])
def test_independent_undetermined_counts_only_with_real_source_and_no_technical_pending(research, valid_source):
    db, service, contract, science, mandate = _science(research)
    first = service.create_version(idea_request(contract))
    science.sync_families()
    decision = _decision(mandate, first, science)
    admitted = science.admit(decision, _job(db, "author-undetermined"))
    second = service.create_version(idea_request(contract, head=first["version_id"], key="undetermined-revision",
        payload={**first["payload"], "prediction": "A changed prospective observation requires inspection."}))
    outcome = science.record_outcome("author-undetermined", decision, {"status": "done", "version_id": second["version_id"]})
    assert not outcome["independently_checked"]
    audit = {"verdict": "approve", "progress_assessments": [{"outcome_step_id": "author-undetermined",
        "problem_id": admitted["problem_ids"][0], "judgment": "undetermined",
        "evidence_refs": [second["version_id"] if valid_source else "nonexistent-source"],
        "reason": "Independent inspection cannot establish a research improvement"}]}
    _job(db, "undetermined-auditor", step="audit-undetermined", kind="policy_audit", result=audit)
    if valid_source:
        science.apply_audit({**audit, "audit_job_id": "undetermined-auditor"}, "audit-undetermined")
    else:
        with pytest.raises(FrameworkError) as missing:
            science.apply_audit({**audit, "audit_job_id": "undetermined-auditor"}, "audit-undetermined")
        assert missing.value.code == "progress_evidence_missing"
    route = science._window_progress(admitted["strategy_window_id"])
    assert route["completed_checked_rounds"] == int(valid_source)
    assert route["no_progress_streak"] == int(valid_source)


def test_author_audit_and_partial_stage_review_are_one_scientific_round(research):
    db, service, contract, science, mandate = _science(research)
    first = service.create_version(idea_request(contract))
    approve(db, service, first, overrides={"rq:rq-1": "partial"})
    science.sync_families()
    family = science.family_for(first["version_id"])
    problem = science.register_problem(family, {"criterion": "rq:rq-1", "stage": "idea", "required_action": "resolve"})
    author = _decision(mandate, first, science, problems=[problem])
    admitted = science.admit(author, _job(db, "author-round"))
    second = service.create_version(idea_request(contract, head=first["version_id"], key="round-revision",
        payload={**first["payload"], "prediction": "A changed prediction that still needs direct support."}))
    written = science.record_outcome("author-round", author, {"status": "done", "version_id": second["version_id"]})
    audit = {"verdict": "approve", "progress_assessments": [{"outcome_step_id": "author-round", "problem_id": problem,
        "judgment": "undetermined", "evidence_refs": [second["version_id"]], "reason": "The changed prediction still has the original unresolved issue"}]}
    _job(db, "round-audit-job", step="round-audit-step", kind="policy_audit", result=audit)
    science.apply_audit({**audit, "audit_job_id": "round-audit-job"}, "round-audit-step")
    approve(db, service, second, overrides={"rq:rq-1": "partial"})
    review = _decision(mandate, second, science, action="review_version", problems=[problem])
    reviewed_admission = science.admit(review, _job(db, "review-round"))
    reviewed = science.record_outcome("review-round", review, {"status": "done", "review_status": "needs_revision", "version_id": second["version_id"]})
    assert written["scientific_round_id"] == reviewed["scientific_round_id"]
    assert admitted["strategy_window_id"] == reviewed_admission["strategy_window_id"]
    progress = science._window_progress(admitted["strategy_window_id"])
    assert progress["completed_checked_rounds"] == 1
    assert progress["no_progress_streak"] == 1


def test_five_independently_checked_rounds_close_only_stable_problem_strategy(research):
    db, service, contract, science, mandate = _science(research)
    current = service.create_version(idea_request(contract))
    science.sync_families()
    family = science.family_for(current["version_id"])
    problem = science.register_problem(family, {"criterion": "rq:rq-1", "stage": "idea", "required_action": "resolve"})
    window = None
    for index in range(5):
        approve(db, service, current, overrides={"rq:rq-1": "partial"})
        decision = _decision(mandate, current, science, action="review_version", problems=[problem], label=f"name-{index}")
        job = _job(db, f"review-job-{index}")
        admission = science.admit(decision, job)
        outcome = science.record_outcome(job, decision, {"status": "done", "version_id": current["version_id"], "verified": True})
        assert outcome["research_progress"] != "verified"
        window = admission["strategy_window_id"]
        if index < 4:
            current = service.create_version(idea_request(contract, head=current["version_id"], key=f"revision-{index}",
                payload={**current["payload"], "prediction": f"A distinct predicted observation {index}."}))
            science.sync_families()
    route = science._window_progress(window)
    assert route["closed"] and route["no_progress_streak"] == 5
    dummy = science.register_problem(family, {"criterion": "another-issue", "stage": "idea", "required_action": "resolve"})
    changed = _decision(mandate, current, science, action="review_version", problems=[problem, dummy], label="renamed route")
    with pytest.raises(FrameworkError) as error:
        science.admit(changed, _job(db, "sixth"))
    assert error.value.code == "strategy_stagnant"
    assert science.mandate()["active"]
    assert science.progress(family)["auto_revision_count"] == 0


def test_eligible_gate_without_scientific_change_is_not_progress(research):
    db, service, contract, science, mandate = _science(research)
    version = service.create_version(idea_request(contract))
    approve(db, service, version)
    science.sync_families()
    decision = _decision(mandate, version, science, action="review_version")
    science.admit(decision, _job(db, "review"))
    result = science.record_outcome("review", decision, {"status": "done", "version_id": version["version_id"], "verified": True})
    assert result["stage_qualification"]["qualification"] == "eligible"
    assert result["research_progress"] == "none"
    assert not result["verified_evidence"]


def test_user_response_is_cas_idempotent_authority_change_not_money_grant(research):
    db, service, contract, science, mandate = _science(research)
    question = science.request_user_input({"status": "needs_user_decision", "question": "Allow another candidate?",
        "reason": "Current allocation is exhausted", "expected_mandate_version": mandate["version_id"], "idempotency_key": "question"})
    answer = {"mandate_changes": {"candidate_max": 4}, "amount_microusd": 1_000_000}
    response = science.respond(question["request_id"], expected_mandate_version=mandate["version_id"], idempotency_key="answer", answer=answer)
    assert not response["budget_granted"]
    assert response["mandate_version"] != mandate["version_id"]
    assert science.respond(question["request_id"], expected_mandate_version=mandate["version_id"], idempotency_key="answer", answer=answer) == response
    with pytest.raises(FrameworkError) as stale:
        science.admit({"action": "inspect", "mandate_version": mandate["version_id"]}, _job(db, "stale-decision"))
    assert stale.value.code == "stale_snapshot"
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='execution_grants'")


def test_missing_contract_can_persist_resource_question_without_science_authority(tmp_path):
    db = Database(tmp_path / "research.db")
    science = PolicyScienceService(db.conn)
    science.initialize()
    question = science.request_user_input({"status": "needs_resources", "question": "Provide the research topic and materials",
        "reason": "No research contract exists", "idempotency_key": "request"})
    answer = science.respond(question["request_id"], expected_mandate_version=None, idempotency_key="response", answer="I will add materials")
    assert answer["mandate_version"] is None and not answer["budget_granted"]
    assert science.mandate() is None
    db.close()


def test_explicit_contract_change_versions_mandate_without_resetting_history(research):
    db, service, contract, science, mandate = _science(research)
    version = service.create_version(idea_request(contract))
    science.sync_families()
    decision = _decision(mandate, version, science)
    science.admit(decision, _job(db, "old-contract-work"))
    before = [dict(value) for value in db.fetchall("SELECT * FROM policy_science_admissions")]
    calls = [dict(value) for value in db.fetchall("SELECT * FROM calls")]
    updated_contract = service.register_contract({"topic": "Test competing source-grounded hypotheses",
        "rq_ids": ["rq-1", "rq-2"], "research_questions": ["What changed in the contrast?", "Can it generalize?"]},
        expected_version=contract["version_id"])
    updated = science.ensure_mandate(updated_contract["version_id"])
    assert updated["previous_version"] == mandate["version_id"]
    assert updated["scientific_caps"] == mandate["scientific_caps"]
    assert science.ensure_mandate(updated_contract["version_id"]) == updated
    with pytest.raises(FrameworkError) as stale:
        science.admit(decision, _job(db, "stale-contract-decision"))
    assert stale.value.code == "stale_snapshot"
    assert [dict(value) for value in db.fetchall("SELECT * FROM policy_science_admissions")] == before
    assert [dict(value) for value in db.fetchall("SELECT * FROM calls")] == calls


@pytest.mark.parametrize("result_status", [{"status": "unknown"}, {"status": "done", "review_status": "unavailable"},
                                           {"status": "done", "review_status": "pending"}])
def test_technical_pending_and_author_claim_cannot_verify_scientific_progress(research, result_status):
    db, service, contract, science, mandate = _science(research)
    version = service.create_version(idea_request(contract))
    science.sync_families()
    decision = _decision(mandate, version, science)
    admission = science.admit(decision, _job(db, "technical"))
    outcome = science.record_outcome("technical", decision, {**result_status, "version_id": version["version_id"], "verified": True})
    assert outcome["execution_result"] == "technical_pending"
    assert science._window_progress(admission["strategy_window_id"])["completed_checked_rounds"] == 0
    problem = admission["problem_ids"][0]
    forged = {"verdict": "approve", "progress_assessments": [{"outcome_step_id": "technical", "problem_id": problem,
        "judgment": "confirmed", "evidence_refs": [version["version_id"]], "reason": "The author claims progress"}]}
    with pytest.raises(FrameworkError) as error:
        science.apply_audit({**forged, "audit_job_id": "technical"}, "audit-step")
    assert error.value.code == "audit_unbound"


def test_abandoned_family_releases_active_candidate_capacity_but_keeps_admissions(research):
    db, service, contract, science, mandate = _science(research)
    versions = [service.create_version(idea_request(contract, artifact=f"idea-{i}", key=f"idea-{i}",
        payload={**idea_request(contract).payload, "prediction": f"Distinct prospective observation {i}."})) for i in range(3)]
    science.sync_families()
    request = {"action": "author_artifact", "artifact_kind": "idea", "mandate_version": mandate["version_id"],
        "parent_versions": [], "evidence_refs": ["e1"], "proposed_change": "Explore another scientifically distinct hypothesis"}
    with pytest.raises(FrameworkError) as error:
        science.admit(request, _job(db, "too-many"))
    assert error.value.code == "candidate_capacity"
    family = science.family_for(versions[0]["version_id"])
    science.conclude({"status": "direction_abandoned", "family_id": family, "mandate_version": mandate["version_id"],
        "reason": "The current route cannot answer the question", "idempotency_key": "abandon",
        "scope": {"family_id": family}, "alternatives": ["Explore a different contrast"],
        "reopen_conditions": ["New admissible material becomes available"]})
    assert science.admit(request, _job(db, "new-direction"))["family_id"] == "topic"
    assert len(science.observation()["families"]) == 3
    assert sum(family["active"] for family in science.observation()["families"]) == 2


def _fork_candidate(db, service, contract, science, mandate, origin, suffix):
    decision = {**_decision(mandate, origin, science), "parameters": {"fork": True},
                "proposed_change": "Investigate the distinct prospective contrast " + suffix}
    job = _job(db, "fork-job-" + suffix)
    science.admit(decision, job)
    fork = service.create_version(idea_request(contract, artifact="fork-" + suffix, key="fork-" + suffix,
        payload={**origin["payload"], "prediction": "The distinct prospective contrast " + suffix + " changes the observation."}))
    science.bind_family(fork["version_id"], origin["version_id"], reason=decision["reason"])
    science.record_outcome(job, decision, {"status": "done", "version_id": fork["version_id"]})
    return fork


def _abandon(science, mandate, *, key, version=None, family=None, scope="Only this exact prospective candidate"):
    return science.conclude({"status": "direction_abandoned", "version_id": (version or {}).get("version_id"),
        "family_id": family, "mandate_version": mandate["version_id"], "reason": "The bounded investigation remains unsupported",
        "idempotency_key": key, "scope": scope, "alternatives": ["Consider a different justified contrast"],
        "reopen_conditions": ["An independently audited new action establishes a reason to reopen"]})


def _approve_action(db, decision, job):
    from edara.framework.policy.db import ensure_schema
    ensure_schema(db)
    audit = {"verdict": "approve", "reason": "The explicit reopening action and its reason are appropriate."}
    audit_job = _job(db, job + "-audit", step=job, kind="policy_audit", result=audit)
    db.execute("UPDATE jobs SET payload=? WHERE job_id=?", (json.dumps({"step_id": job, "decision": decision}), audit_job))
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,"
               "decision_json,audit_job_id,audit_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (job, "fixture-policy", 0, job, "fixture", decision["action"], json.dumps(decision), audit_job,
                json.dumps(audit), "audited", "now", job))
    db.conn.commit()


def test_same_family_forks_fill_candidate_capacity_but_one_artifact_revision_does_not(research):
    db, service, contract, science, mandate = _science(research)
    origin = service.create_version(idea_request(contract))
    science.sync_families()
    forks = [_fork_candidate(db, service, contract, science, mandate, origin, str(i)) for i in (1, 2)]
    family = science.family_for(origin["version_id"])
    assert {science.family_for(v["version_id"]) for v in [origin, *forks]} == {family}
    assert set(science.observation()["active_candidate_artifact_ids"]) == {v["artifact_id"] for v in [origin, *forks]}
    before = science.progress(family)["auto_revision_count"]
    with pytest.raises(FrameworkError) as full:
        _fork_candidate(db, service, contract, science, mandate, origin, "fourth")
    assert full.value.code == "candidate_capacity"
    decision = {**_decision(mandate, origin, science), "proposed_change": "Revise the existing candidate contrast in place"}
    science.admit(decision, _job(db, "same-artifact-revision"))
    revised = service.create_version(idea_request(contract, head=origin["version_id"], key="same-artifact-revision",
        payload={**origin["payload"], "falsifier": "The revised controlled contrast yields no predicted difference."}))
    science.record_outcome("same-artifact-revision", decision, {"status": "done", "version_id": revised["version_id"]})
    assert len(science.observation()["active_candidate_artifact_ids"]) == 3
    assert science.progress(family)["auto_revision_count"] == before + 1


@pytest.mark.parametrize("through_method", [False, True])
def test_abandon_one_fork_keeps_other_candidates_active_and_family_history_shared(research, through_method):
    db, service, contract, science, mandate = _science(research)
    origin = service.create_version(idea_request(contract))
    science.sync_families()
    first = _fork_candidate(db, service, contract, science, mandate, origin, "one")
    second = _fork_candidate(db, service, contract, science, mandate, origin, "two")
    family = science.family_for(origin["version_id"])
    before = science.progress(family)["auto_revision_count"]
    target = origin
    if through_method:
        from tests.framework.test_research_versions import promotion
        approve(db, service, origin)
        service.promote(promotion(service, origin))
        target = service.create_version({"artifact_id": "method-origin", "kind": "method", "expected_head": None,
            "topic_contract_version": contract["version_id"], "dependency_version_ids": [origin["version_id"]],
            "idempotency_key": "method-origin", "reason": "Express the exact selected contrast as a prospective method",
            "execution_context": {"source": "test", "actor": "author"}, "payload": {
                "title": "A method for the exact contrast", "steps": ["Compare the specified observation units"],
                "validation": ["A null contrast falsifies the proposed prediction"],
                "risks": ["The design has not been executed"], "required_evidence": ["e1"]}})
        science.sync_families()
    receipt = _abandon(science, mandate, key="abandon-origin-only", version=target, family=family)
    assert receipt["abandonment_scope"]["level"] == "candidate"
    assert set(science.observation()["active_candidate_artifact_ids"]) == {first["artifact_id"], second["artifact_id"]}
    assert science.observation()["families"][0]["active"]
    assert science.progress(family)["auto_revision_count"] == before
    replacement = _fork_candidate(db, service, contract, science, mandate, first, "replacement")
    assert len(science.observation()["active_candidate_artifact_ids"]) == 3
    assert science.family_for(replacement["version_id"]) == family
    assert science.progress(family)["auto_revision_count"] == before + 1
    assert origin["version_id"] in science.observation()["families"][0]["version_ids"]


def test_route_abandonment_closes_only_route_and_never_releases_a_candidate_slot(research):
    db, service, contract, science, mandate = _science(research)
    origin = service.create_version(idea_request(contract))
    science.sync_families()
    for suffix in ("one", "two"):
        _fork_candidate(db, service, contract, science, mandate, origin, suffix)
    decision = _decision(mandate, origin, science)
    admitted = science.admit(decision, _job(db, "route-work"))
    _abandon(science, mandate, key="abandon-route", version=origin,
             scope={"level": "route", "strategy_window_id": admitted["strategy_window_id"]})
    assert science._window_progress(admitted["strategy_window_id"])["closed"]
    assert len(science.observation()["active_candidate_artifact_ids"]) == 3
    with pytest.raises(FrameworkError) as full:
        _fork_candidate(db, service, contract, science, mandate, origin, "fourth")
    assert full.value.code == "candidate_capacity"


def test_inactive_candidate_reopening_requires_capacity_exact_audit_and_successful_outcome(research):
    db, service, contract, science, mandate = _science(research)
    origin = service.create_version(idea_request(contract))
    science.sync_families()
    _abandon(science, mandate, key="abandon-to-reopen", version=origin)
    renamed = service.create_version(idea_request(contract, head=origin["version_id"], key="manual-title",
        payload={**origin["payload"], "title": "A different display title"}))
    science.sync_families()
    assert science.observation()["active_candidate_artifact_ids"] == []
    decision = _decision(mandate, renamed, science)
    with pytest.raises(FrameworkError) as unaudited:
        science.admit(decision, _job(db, "unaudited-reopening"))
    assert unaudited.value.code == "candidate_reactivation_unverified"
    job = _job(db, "audited-reopening")
    _approve_action(db, decision, job)
    accepted = science.admit(decision, job)
    assert accepted["candidate_activation"]["reason"] == decision["proposed_change"]
    assert science.observation()["active_candidate_artifact_ids"] == []
    revised = service.create_version(idea_request(contract, head=renamed["version_id"], key="reopened-revision",
        payload={**renamed["payload"], "prediction": "The newly justified comparison predicts a different observation."}))
    science.record_outcome(job, decision, {"status": "done", "version_id": revised["version_id"]})
    assert science.observation()["active_candidate_artifact_ids"] == [origin["artifact_id"]]
    assert science.family_for(revised["version_id"]) == science.family_for(origin["version_id"])
    _abandon(science, mandate, key="abandon-again", version=revised)
    for index in range(3):
        service.create_version(idea_request(contract, artifact=f"new-{index}", key=f"new-{index}",
            payload={**origin["payload"], "prediction": f"A different independent contrast {index}."}))
    science.sync_families()
    retry = {**_decision(mandate, revised, science), "proposed_change": "A further justified reopening"}
    retry_job = _job(db, "full-reopening")
    _approve_action(db, retry, retry_job)
    with pytest.raises(FrameworkError) as full:
        science.admit(retry, retry_job)
    assert full.value.code == "candidate_capacity"


def test_new_idea_cannot_claim_an_existing_family_without_an_originating_fork(research):
    db, service, contract, science, mandate = _science(research)
    origin = service.create_version(idea_request(contract))
    science.sync_families()
    decision = {"action": "author_artifact", "artifact_kind": "idea", "mandate_version": mandate["version_id"],
                "family_id": science.family_for(origin["version_id"]), "evidence_refs": ["e1"],
                "proposed_change": "Claim another existing family's work allocation"}
    with pytest.raises(FrameworkError) as invalid:
        science.admit(decision, _job(db, "forged-family"))
    assert invalid.value.code == "family_unbound"


def test_initial_topic_admission_counts_toward_its_eventual_family_scientific_cap(research):
    db, service, contract, science, mandate = _science(research)
    decision = {"action": "author_artifact", "artifact_kind": "idea", "mandate_version": mandate["version_id"],
                "evidence_refs": ["e1"], "proposed_change": "Create the initial prospective contrast"}
    science.admit(decision, _job(db, "initial-topic-work"))
    version = service.create_version(idea_request(contract))
    science.record_outcome("initial-topic-work", decision, {"status": "done", "version_id": version["version_id"]})
    family = science.family_for(version["version_id"])
    question = science.request_user_input({"status": "needs_user_decision", "question": "Set an explicit family action limit?",
        "reason": "Limit this family to its already completed author action", "expected_mandate_version": mandate["version_id"],
        "idempotency_key": "cap-question"})
    science.respond(question["request_id"], expected_mandate_version=mandate["version_id"], idempotency_key="cap-answer",
                    answer={"mandate_changes": {"scientific_caps": {family: 1}}})
    with pytest.raises(FrameworkError) as capped:
        science.admit(_decision(science.mandate(), version, science), _job(db, "over-family-cap"))
    assert capped.value.code == "scientific_cap_exhausted"


def test_query_and_result_limit_bind_work_without_resetting_strategy_window(research):
    db, _, _, science, mandate = _science(research)
    science.sync_families()
    decision = {"action": "seek_evidence", "mandate_version": mandate["version_id"],
        "problem_ids": [science.observation()["problems"][0]["problem_id"]],
        "strategy": {"kind": "seek", "mechanism": "Locate observations relevant to the same unresolved question"},
        "proposed_change": "Search for bounded source observations", "parameters": {"queries": ["first source contrast"]}}
    first = science.admit(decision, _job(db, "query-first"))
    second_decision = {**decision, "parameters": {"queries": ["second source contrast"]}}
    second = science.admit(second_decision, _job(db, "query-second"))
    expanded = science.admit({**second_decision, "parameters": {**second_decision["parameters"], "max_results": 8}},
                              _job(db, "query-expanded"))
    assert len({value["fingerprint"] for value in (first, second, expanded)}) == 3
    assert len({value["strategy_window_id"] for value in (first, second, expanded)}) == 1
    with pytest.raises(FrameworkError) as duplicate:
        science.admit(second_decision, _job(db, "query-duplicate"))
    assert duplicate.value.code == "revision_no_progress"


def test_source_identity_binds_admission_work_but_hit_alias_and_metadata_do_not(research):
    from edara.framework.scout.db import ensure_schema
    db, _, _, science, mandate = _science(research)
    ensure_schema(db)
    science.sync_families()
    for hit, external, title in (("hit-one", "source-one", "Original title"), ("hit-two", "source-two", "Other title"),
                                 ("hit-alias", "source-one", "Metadata wording changed")):
        db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (hit, "query", "fixture", external, title, "[]", "2026",
                    "https://example.test/" + external, title, "discovered", external, "now"))
    db.conn.commit()
    decision = {"action": "admit_evidence", "mandate_version": mandate["version_id"], "target": "hit-one",
                "problem_ids": [science.observation()["problems"][0]["problem_id"]],
                "strategy": {"kind": "admit", "mechanism": "Read the source for the same unresolved question"}}
    first = science.admit(decision, _job(db, "admit-first-source"))
    second = science.admit({**decision, "target": "hit-two"}, _job(db, "admit-second-source"))
    assert first["fingerprint"] != second["fingerprint"]
    assert first["strategy_window_id"] == second["strategy_window_id"]
    with pytest.raises(FrameworkError) as alias:
        science.admit({**decision, "target": "hit-alias"}, _job(db, "admit-source-alias"))
    assert alias.value.code == "revision_no_progress"


def test_r1_binding_change_allows_required_review_without_claiming_research_progress(research):
    db, service, contract, science, mandate = _science(research)
    original = service.create_version(idea_request(contract))
    science.sync_families()
    first_decision = _decision(mandate, original, science, action="review_version")
    first = science.admit(first_decision, _job(db, "review-before-title"))
    approve(db, service, original)
    science.record_outcome("review-before-title", first_decision, {"status": "done", "version_id": original["version_id"]})
    renamed = service.create_version(idea_request(contract, head=original["version_id"], key="renamed-title",
        payload={**original["payload"], "title": "An updated display title"}))
    science.sync_families()
    second_decision = _decision(mandate, renamed, science, action="review_version")
    second = science.admit(second_decision, _job(db, "review-after-title"))
    approve(db, service, renamed)
    outcome = science.record_outcome("review-after-title", second_decision, {"status": "done", "version_id": renamed["version_id"]})
    assert first["fingerprint"] != second["fingerprint"]
    assert first["strategy_window_id"] == second["strategy_window_id"]
    assert outcome["research_progress"] == "none"


def test_new_root_idea_may_cite_a_candidate_problem_as_motivation(research):
    db, service, contract, science, mandate = _science(research)
    idea = service.create_version(idea_request(contract))
    science.sync_families()
    family = science.family_for(idea["version_id"])
    problem = science.register_problem(family, {"criterion": "measurement", "stage": "idea"})
    decision = {
        "action": "author_artifact", "mandate_version": mandate["version_id"],
        "target_version": None, "family_id": None, "problem_ids": [problem],
        "artifact_kind": "idea", "evidence_refs": ["e1", "e2"], "parent_versions": [],
        "strategy": {"kind": "new_direction", "name": "new-root",
                     "mechanism": "A distinct direction motivated by the open measurement problem"},
        "proposed_change": "Create an independent root direction",
        "reason": "The open problem motivates a separate Idea lineage",
    }
    receipt = science.admit(decision, _job(db, "new-root-motivation"))
    assert receipt["family_id"] == "topic"
    assert problem in receipt["problem_ids"]


def test_review_route_filters_problems_from_another_family(research):
    db, service, contract, science, mandate = _science(research)
    idea = service.create_version(idea_request(contract))
    other = service.create_version(idea_request(contract, artifact="other", key="other-review",
        payload={**idea["payload"], "mechanism": "A different scientific mechanism."}))
    science.sync_families()
    foreign = science.register_problem(science.family_for(other["version_id"]),
                                       {"criterion": "control", "stage": "idea"})
    decision = {**_decision(mandate, idea, science, action="review_version", problems=[foreign]),
                "artifact_kind": None}
    receipt = science.admit(decision, _job(db, "review-route-filter"))
    assert foreign not in receipt["problem_ids"]


def test_administrative_and_targeted_actions_filter_foreign_problems(research):
    db, service, contract, science, mandate = _science(research)
    idea = service.create_version(idea_request(contract))
    other = service.create_version(idea_request(contract, artifact="other-filter", key="other-filter",
        payload={**idea["payload"], "mechanism": "Another scientific mechanism."}))
    science.sync_families()
    own = science.register_problem(science.family_for(idea["version_id"]),
                                   {"criterion": "measurement", "stage": "idea"})
    foreign = science.register_problem(science.family_for(other["version_id"]),
                                       {"criterion": "control", "stage": "idea"})
    inspect_decision = {**_decision(mandate, idea, science, action="inspect", problems=[foreign]),
                        "target_version": None, "family_id": None, "artifact_kind": None}
    receipt = science.admit(inspect_decision, _job(db, "inspect-foreign-problem"))
    assert receipt["problem_ids"] == []
    revise = {**_decision(mandate, idea, science, action="author_artifact", problems=[own, foreign])}
    receipt = science.admit(revise, _job(db, "author-mixed-problem"))
    assert own in receipt["problem_ids"]
    assert foreign not in receipt["problem_ids"]


def test_passing_topic_criterion_and_seek_evidence_label_do_not_stagnate_across_reviews(research):
    db, service, contract, science, mandate = _science(research)
    science.sync_families()
    rq_problem = next(p["problem_id"] for p in science.observation()["problems"] if p.get("criterion") == "rq:rq-1")
    evidence_problem = science.register_problem("topic", {"criterion": "research_design", "stage": "evidence", "required_action": "seek_evidence"})
    idea = service.create_version(idea_request(contract))
    science.sync_families()
    family = science.family_for(idea["version_id"])
    blocker = science.register_problem(family, {"criterion": "constraints", "stage": "idea", "required_action": "resolve"})
    current = idea
    last_window = None
    for index in range(6):
        author_decision = _decision(mandate, current, science, action="author_artifact",
                                    problems=[rq_problem, evidence_problem, blocker], label=f"iter-{index}")
        author_job = _job(db, f"author-pass-{index}")
        science.admit(author_decision, author_job)
        current = service.create_version(idea_request(contract, head=current["version_id"], key=f"pass-rev-{index}",
            payload={**current["payload"], "prediction": f"Distinct testable prediction {index}."}))
        science.sync_families()
        science.record_outcome(author_job, author_decision, {"status": "done", "version_id": current["version_id"]})
        approve(db, service, current, overrides={"constraints": "partial"})
        review_decision = _decision(mandate, current, science, action="review_version",
                                    problems=[rq_problem, evidence_problem], label=f"iter-{index}")
        review_job = _job(db, f"review-pass-{index}")
        admitted = science.admit(review_decision, review_job)
        science.record_outcome(review_job, review_decision, {"status": "done", "version_id": current["version_id"], "verified": True})
        last_window = admitted["strategy_window_id"]
    progress = science._window_progress(last_window)
    assert not progress["closed"]
    assert progress["no_progress_streak"] == 0


def test_unchanged_rereview_does_not_reset_prior_criterion_failure_streak(research):
    db, service, contract, science, mandate = _science(research)
    current = service.create_version(idea_request(contract))
    science.sync_families()
    family = science.family_for(current["version_id"])
    problem = science.register_problem(family, {"criterion": "rq:rq-1", "stage": "idea", "required_action": "resolve"})
    last_window = None
    for index in range(5):
        approve(db, service, current, overrides={"rq:rq-1": "partial"})
        decision = _decision(mandate, current, science, action="review_version", problems=[problem], label=f"fail-{index}")
        job = _job(db, f"fail-job-{index}")
        admitted = science.admit(decision, job)
        science.record_outcome(job, decision, {"status": "done", "version_id": current["version_id"]})
        last_window = admitted["strategy_window_id"]
        if index < 4:
            current = service.create_version(idea_request(contract, head=current["version_id"], key=f"fail-rev-{index}",
                payload={**current["payload"], "prediction": f"Failing prediction {index}."}))
            science.sync_families()
    approve(db, service, current)
    recheck = _decision(mandate, current, science, action="review_version", problems=[problem], label="recheck-unchanged")
    recheck_job = _job(db, "recheck-job")
    with pytest.raises(FrameworkError) as err:
        science.admit(recheck, recheck_job)
    assert err.value.code == "strategy_stagnant"
    assert science._window_progress(last_window)["closed"]
