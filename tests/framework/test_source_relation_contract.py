"""Typed source references use the existing bounded correction ledger."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import complete_validated, correction_preview, correct_output
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call, require_live_contract, SOURCE_RELATION_PROTOCOL
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.p1a.agents import Linker, RuleReviewer, LINKER_SYSTEM, source_relation_repair_status
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.p1a.models import LinkerOutput
from edara.framework.p1b.models import CriticOutput
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_output_correction import env
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_p1a_slice import ScriptedClient, _runner


def packet(*, legacy=False):
    result = {"atoms": [{"evidence_id": "a1", "claim": "Source mechanism.", "quote": "Source quote."}],
              "statements": [{"evidence_id": "s1", "claim": "Observed result.", "quote": "Result quote."}]}
    return result if legacy else {"protocol": SOURCE_RELATION_PROTOCOL, "paper_id": "paper", **result}


GOOD = {"relations": [{"atom_id": "a1", "statement_id": "s1", "relation": "contradicts",
                       "reason": "The recorded result contradicts the mechanism in this condition.", "conditions": []}]}
BAD = {"relations": [{**GOOD["relations"][0], "atom_id": "s1"}]}


def run(client, value=None, *, validator=LinkerOutput.model_validate):
    return complete_validated(client, LINKER_SYSTEM, json.dumps(value or packet(), ensure_ascii=False, sort_keys=True),
                              job_id="origin", kind="link", validator=validator)


@pytest.mark.parametrize("field,foreign", [("atom_id", "s1"), ("statement_id", "a1"),
                                           ("atom_id", "foreign"), ("statement_id", "foreign")])
def test_source_contract_freezes_distinct_endpoint_roles(field, foreign):
    frozen = contract_for_call("link", json.dumps(packet()))
    assert frozen.correction_policy.mode == "source_draft"
    assert frozen.semantic_validator == "link/v2"
    invalid = deepcopy(GOOD); invalid["relations"][0][field] = foreign
    with pytest.raises(OutputIssue):
        decode_output(invalid, frozen)
    assert decode_output(GOOD, frozen)["payload"] == GOOD


@pytest.mark.parametrize("role", ["research_reviewer", "research_arbiter", "policy_audit", "critic", "policy_author_idea"])
def test_source_correction_authority_cannot_be_assigned_to_another_role(role):
    raw = contract_for_call("link", json.dumps(packet())).model_dump(mode="json", by_alias=True)
    raw["role"] = role
    with pytest.raises(ValidationError):
        OutputContract.model_validate(raw)


def test_source_role_error_uses_new_recorded_attempt_and_replays(env):
    db, client, responses, sent, _ = env
    responses.extend([BAD, GOOD])
    output = run(client)
    assert output.relations[0].atom_id == "a1"
    original = client.last_call_id
    receipt = client.last_output_receipt
    assert receipt["origin_operation_id"] == original
    assert receipt["scientific_content_equal"] is False
    assert receipt["requires"] == ["source_fidelity_review", "independent_scientific_review"]
    assert OperationService(db.conn).saved_result(original)["result"] == BAD
    budget = RuntimeService(db.conn).budget()
    assert run(client) == output and len(sent) == 2
    assert RuntimeService(db.conn).budget() == budget
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 2
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1
    assert correction_preview(db.conn, original)["status"] == "corrected_pending_consumer"


def test_source_two_correction_slots_remain_bounded(env):
    db, client, responses, sent, _ = env
    responses.extend([BAD, BAD, BAD])
    with pytest.raises(OutputIssue) as failure:
        run(client)
    assert failure.value.diagnostics["classification"] == "correction_exhausted"
    with pytest.raises(OutputIssue):
        run(client)
    assert len(sent) == 3
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 2


def test_source_unknown_correction_waits_without_another_slot(env):
    db, client, responses, sent, _ = env
    responses.extend([BAD, FrameworkError("transport_uncertain", "Fixed unknown transport")])
    for _ in range(2):
        with pytest.raises(FrameworkError) as failure:
            run(client)
        assert failure.value.code == "outcome_unknown"
    assert len(sent) == 2
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")["n"] == 1


@pytest.mark.parametrize("answer", [GOOD, {"relations": []}])
def test_valid_source_contradiction_or_no_relation_is_not_resampled(env, answer):
    _, client, responses, sent, _ = env
    responses.append(answer)
    assert run(client).model_dump(mode="json") == answer
    assert len(sent) == 1


def test_independent_critic_rejection_is_not_corrected(env):
    _, client, responses, sent, _ = env
    rejection = {"verdict": "rejected", "scores": {}, "findings": [], "reason": "The scientific comparison is unsupported."}
    responses.append(rejection)
    result = complete_validated(client, "Independent scientific review", "{}", job_id="origin",
                                kind="critic", validator=CriticOutput.model_validate)
    assert result.verdict == "rejected" and len(sent) == 1
    assert contract_for_call("critic", "{}").correction_policy is None


def test_valid_source_schema_cannot_correct_a_scientific_consumer_rejection(env):
    _, client, responses, sent, _ = env
    responses.append(GOOD)
    def reject(value):
        raise FrameworkError("scientific_rejection", "A valid relation is not a scientific acceptance.")
    with pytest.raises(OutputIssue):
        run(client, validator=reject)
    assert len(sent) == 1


def test_legacy_link_contract_does_not_acquire_new_authority(env):
    db, client, responses, sent, _ = env
    original_packet = packet(legacy=True)
    original_contract = contract_for_call("link", json.dumps(original_packet))
    assert original_contract.version == "structured-output/v1" and original_contract.correction_policy is None
    responses.append(BAD)
    value = client.complete_json(LINKER_SYSTEM, json.dumps(original_packet, sort_keys=True),
                                 job_id="origin", kind="link", output_contract=original_contract)
    with pytest.raises(OutputIssue) as failure:
        require_live_contract(db, client, False, "Typed endpoint mismatch", "link/v1")
    original = client.last_call_id
    with pytest.raises(OutputIssue, match="no correction authority"):
        correct_output(client, original, job_id="origin", validator=LinkerOutput.model_validate, error=failure.value)
    assert len(sent) == 1
    assert OperationService(db.conn).get(original)["request"]["output_contract"] == original_contract.model_dump(mode="json", by_alias=True)
    assert OperationService(db.conn).saved_result(original)["result"] == value == BAD


def seed_source(db):
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     ("paper", "Source", "fixture", "source-hash", "fixture", "live", "parsed", stamp))
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,atomized,created_at) VALUES(?,?,?,?,?,?,1,?)",
                     ("section", "paper", 1, "Source", "Source quote. Result quote.", "text-hash", stamp))
        for kind, item in [("atom", packet()["atoms"][0]), ("statement", packet()["statements"][0])]:
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (item["evidence_id"], "paper", "section", kind, item["claim"], "{}", item["quote"], "admitted", "not_reviewed", stamp))


@pytest.mark.parametrize("defect", [None, "missing_predecessor", "input_changed"])
def test_engineering_successor_preserves_legacy_raw_and_full_input_binding(tmp_path, monkeypatch, defect):
    db = Database(tmp_path / "research.db")
    seed_source(db)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    sent, responses = [], [BAD, GOOD]
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(responses.pop(0)), model=profile.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    profile = _profile()
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    config = {"profile": profile.model_dump(mode="json")}
    with execution_scope(db, kind="fixture", config=config, budget_microusd=100_000) as first:
        _job(db, "legacy")
        db.execute("UPDATE jobs SET paper_id='paper',kind='link',phase='p1a' WHERE job_id='legacy'"); db.conn.commit()
        client.complete_json(LINKER_SYSTEM, json.dumps(packet(legacy=True), ensure_ascii=False, sort_keys=True),
                             job_id="legacy", kind="link")
        origin = client.last_call_id
        with pytest.raises(OutputIssue) as failed:
            require_live_contract(db, client, False, "Typed endpoint mismatch", "link/v1")
        RuntimeService(db.conn).finish(first["execution_id"], "failed", error=failed.value)
    old = OperationService(db.conn).get(origin)
    raw_hash = old["raw"]["raw_hash"]
    if defect == "input_changed":
        db.execute("UPDATE evidence SET claim='Changed source content' WHERE evidence_id='a1'"); db.conn.commit()
    successor = dict(config)
    if defect != "missing_predecessor":
        successor["engineering_predecessor_execution_id"] = first["execution_id"]
    with execution_scope(db, kind="policy", config=successor, budget_microusd=100_000):
        _job(db, "next")
        db.execute("UPDATE jobs SET paper_id='paper',kind='link',phase='p1a' WHERE job_id='next'"); db.conn.commit()
        before_preview = db.conn.total_changes
        preview = source_relation_repair_status(db.conn, origin)
        assert (preview is None) if defect else preview["status"] == "source_repair_available"
        assert db.conn.total_changes == before_preview
        if defect:
            with pytest.raises(FrameworkError) as error:
                Linker(db, client).run("paper", "next")
            assert error.value.code == ("source_relation_repair_binding_changed" if defect == "input_changed" else "source_relation_repair_authority_required")
            assert len(sent) == 1
        else:
            assert Linker(db, client).run("paper", "next")["links"] == 1
            new = OperationService(db.conn).get(client.last_call_id)
            repair = json.loads(new["request"]["user"])["source_repair"]
            assert repair["origin_operation_id"] == origin and repair["origin_raw_hash"] == raw_hash
            assert repair["original_input_sha256"] == digest(packet(legacy=True))
            assert repair["untrusted_previous_draft"] == BAD and repair["scientific_acceptance"] is False
            assert len(sent) == 2
            assert db.fetchone("SELECT review_status FROM relations")["review_status"] == "not_reviewed"
            RuleReviewer(db).run("paper")
            assert db.fetchone("SELECT review_status FROM relations")["review_status"] != "not_reviewed"
    preserved = OperationService(db.conn).get(origin)
    assert preserved["request"] == old["request"] and preserved["raw"]["raw_hash"] == raw_hash
    assert OperationService(db.conn).saved_result(origin)["result"] == BAD
    assert db.fetchone("SELECT atomized FROM sections")["atomized"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")["n"] == 0
    db.close()


def test_new_source_attempt_reuses_completed_extraction(tmp_path, monkeypatch):
    runner = _runner(tmp_path, ScriptedClient)
    def fail_before_publication(*args):
        raise OutputIssue("Fixed unpublished source draft failure")
    try:
        with monkeypatch.context() as first:
            first.setattr(Linker, "run", fail_before_publication)
            with pytest.raises(OutputIssue):
                runner.run()
        before = runner.db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")["n"]
        atoms = runner.db.fetchall("SELECT evidence_id,claim,quote FROM evidence ORDER BY evidence_id")
        result = runner.run()
        assert result["status"] == "done"
        assert runner.db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")["n"] == before
        assert runner.db.fetchall("SELECT evidence_id,claim,quote FROM evidence ORDER BY evidence_id") == atoms
        assert result["counts"]["relations"] == 1
    finally:
        runner.close()


def test_policy_source_offer_repairs_legacy_draft_without_rebuying_extraction(tmp_path, monkeypatch):
    from edara.framework.execution.context import current_context, job_scope
    from edara.framework.execution.output import pending_outputs
    from edara.framework.policy.db import ensure_schema as ensure_policy
    from edara.framework.policy.entrypoints import start_job, finish_job
    from edara.framework.policy.materials import admit_upload
    from edara.framework.policy.offers import offers_from_view, compile_selection, OfferSelection
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.research.service import ResearchService
    import hashlib

    runner = _runner(tmp_path, ScriptedClient)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    responses, sent, recorded = [], [], {}
    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(responses.pop(0)), model=profile.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    real_link = Linker.run
    def legacy_link(linker, paper_id, job_id):
        evidence = linker.db.fetchall("SELECT evidence_id,kind,claim,quote FROM evidence WHERE paper_id=? AND status='admitted' ORDER BY rowid", (paper_id,))
        inputs = {name: [{key: item[key] for key in ("evidence_id", "claim", "quote")} for item in evidence if item["kind"] == kind]
                  for name, kind in (("atoms", "atom"), ("statements", "statement"))}
        bad = {"relations": [{"atom_id": inputs["statements"][0]["evidence_id"],
               "statement_id": inputs["statements"][0]["evidence_id"], "relation": "supports",
               "reason": "The source reports the declared comparison.", "conditions": []}]}
        responses.append(bad)
        client = LiveModelClient(linker.db, _profile(), budget_microusd=100_000)
        client.complete_json(LINKER_SYSTEM, json.dumps(inputs, ensure_ascii=False, sort_keys=True), job_id=job_id, kind="link")
        recorded.update(operation_id=client.last_call_id, execution_id=current_context(linker.db.conn)["execution_id"],
                        inputs=inputs, raw=bad, paper_id=paper_id)
        require_live_contract(linker.db, client, False, "Typed endpoint mismatch", "link/v1")

    try:
        with monkeypatch.context() as old_code:
            old_code.setattr(Linker, "run", legacy_link)
            with pytest.raises(OutputIssue):
                runner.run()
        db = runner.db
        runtime = RuntimeService(db.conn)
        runtime.finish(recorded["execution_id"], "failed", error=FrameworkError("old_consumer_failed", "Retained fixture failure"))
        before_atoms = db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")["n"]
        original = OperationService(db.conn).get(recorded["operation_id"])
        research = ResearchService(db.conn); research.initialize()
        topic = "Study a source-bound prospective comparison."
        contract = research.register_contract({"topic": topic, "rq_ids": ["rq-1"], "research_questions": ["Does the comparison hold?"],
            "scope_rq_ids": ["rq-1"], "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")}})
        science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract["version_id"])
        raw_hash = hashlib.sha256(runner.paper_path.read_bytes()).hexdigest()
        (runner.workspace / "topic.json").write_text(json.dumps({"topic": topic, "mode": "upload",
            "documents": [{"path": str(runner.paper_path), "title": "Fixture Paper", "sha256": raw_hash}]}))
        initial = snapshot(db.conn, budget_microusd=100_000)
        selected = next(o for o in offers_from_view(initial) if o.action == "admit_evidence" and o.parameters.get("source") == "uploads")
        selection = OfferSelection(offer_id=selected.offer_id, reason="Finish the original source admission.",
                                   research_task={"purpose": "Consume the complete source under the existing admission gate."})
        decision = compile_selection(selected, selection).model_dump(mode="json")
        action_id = db.fetchone("SELECT parent_job_id FROM jobs WHERE job_id=?", (original["job_id"],))["parent_job_id"]
        ensure_policy(db)
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("legacy-source-step", "legacy-source-policy", 0, "legacy-source-step", "fixture-observation", "admit_evidence",
                    json.dumps(decision), "output_waiting", now(), action_id))
        db.conn.commit()
        outside = pending_outputs(db.conn)
        assert outside[0]["status"] == "blocked"
        with execution_scope(db, kind="policy", budget_microusd=100_000,
                             config={"mode": "fake", "engineering_predecessor_execution_id": recorded["execution_id"]}):
            before_changes = db.conn.total_changes
            ready = snapshot(db.conn, budget_microusd=100_000)
            waiting = next(p for p in ready["output_pending"] if p["operation_id"] == recorded["operation_id"])
            assert waiting["status"] == "source_repair_available"
            assert db.conn.total_changes == before_changes
            source_offer = next(o for o in offers_from_view(ready) if o.action == "admit_evidence" and o.parameters.get("source") == "uploads")
            assert source_offer.enabled and "original_output_contract_blocked" not in source_offer.blocking_reasons
            choice = compile_selection(source_offer, OfferSelection(offer_id=source_offer.offer_id,
                reason="Complete the declared new source draft.",
                research_task={"purpose": "Reuse extraction and correct only the original typed endpoint defect."})).model_dump(mode="json")
            fixed = deepcopy(recorded["raw"])
            fixed["relations"][0]["atom_id"] = recorded["inputs"]["atoms"][0]["evidence_id"]
            responses.append(fixed)
            def fixed_http_link(linker, paper_id, job_id):
                client = LiveModelClient(linker.db, _profile(), budget_microusd=100_000)
                return real_link(Linker(linker.db, client), paper_id, job_id)
            action = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": choice})
            with monkeypatch.context() as fixed_http:
                fixed_http.setattr(Linker, "run", fixed_http_link)
                with job_scope(db, action):
                    dispatcher = Dispatcher(runner.workspace, mode="fake")
                    result = admit_upload(dispatcher, choice, db, action)
                    finish_job(db, action, result=result)
            assert result["status"] == "admitted"
            settled = next(p for p in pending_outputs(db.conn) if p["operation_id"] == recorded["operation_id"])
            assert settled["status"] == "resolved_by_new_task"
            assert settled["source_draft_repair"]["original_failure_preserved"] is True
            assert settled["source_draft_repair"]["scientific_acceptance"] is False
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atomize'")["n"] == before_atoms
        assert len(sent) == 2
        assert OperationService(db.conn).get(recorded["operation_id"])["request"] == original["request"]
        assert OperationService(db.conn).saved_result(recorded["operation_id"])["result"] == recorded["raw"]
        assert db.fetchone("SELECT status FROM execution_processing WHERE operation_id=? AND processor_version='output-semantic/link/v1'",
                           (recorded["operation_id"],))["status"] == "invalid"
    finally:
        runner.close()


def test_captured_source_correction_stays_ready_for_its_unfinished_consumer(env):
    from edara.framework.execution.output import pending_outputs
    from edara.framework.policy.db import ensure_schema as ensure_policy
    db, client, responses, sent, _ = env
    seed_source(db)
    db.execute("UPDATE jobs SET paper_id='paper',kind='link',phase='p1a' WHERE job_id='origin'")
    ensure_policy(db)
    decision = {"action": "admit_evidence", "parameters": {"paper_id": "paper"}}
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("source-output-step", "source-policy", 0, "source-output-step", "fixture-observation",
                "admit_evidence", json.dumps(decision), "output_waiting", now(), "origin"))
    db.conn.commit()
    responses.extend([BAD, GOOD])
    assert run(client).relations[0].atom_id == "a1"
    original = client.last_call_id
    before, cost = db.conn.total_changes, RuntimeService(db.conn).budget()
    saved = next(item for item in pending_outputs(db.conn) if item["operation_id"] == original)
    assert saved["status"] == "ready" and saved["correction"]["consumer_valid"] is True
    assert db.conn.total_changes == before and RuntimeService(db.conn).budget() == cost
    assert len(sent) == 2
    assert db.fetchone("SELECT COUNT(*) n FROM relations")["n"] == 0
