"""Pending output scopes come from saved operations and real research state."""
from __future__ import annotations

import json
import sqlite3
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.output import pending_outputs, record_semantic_failure
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy.db import ensure_schema as ensure_policy
from edara.framework.policy.offers import OfferSelection, compile_selection, independent_output_work, offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.scout.db import ensure_schema as ensure_scout
from tests.framework.test_execution_operations import _job
from tests.framework.test_output_execution import SCIENTIFIC, _contract, _mock_send
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offers import author_selection, view
from tests.framework.test_research_versions import research, idea_request, approve, promotion
from tests.framework.experiment_fixture import make_version


def _review_decision(research, version):
    observation = view(research)
    offer = next(item for item in offers_from_view(observation)
                 if item.action == "review_version" and item.target_version == version["version_id"])
    return compile_selection(offer, OfferSelection(offer_id=offer.offer_id,
        reason="Inspect the frozen candidate without changing its scientific content.",
        research_task={"purpose": "Independently evaluate this exact candidate."})).model_dump(mode="json")


def _record_failure(research, monkeypatch, decision, *, source_section=None, semantic=False):
    db = research[0]
    ensure_policy(db)
    _job(db, "action-output")
    db.execute("UPDATE jobs SET kind=?,phase='policy_actions',payload=? WHERE job_id='action-output'",
               ("policy_" + decision["action"], json.dumps({"decision": decision})))
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,"
               "decision_json,status,created_at,action_job_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("blocked-step", "fixture-policy", 0, "fixture-output", "fixture-observation", decision["action"],
                json.dumps(decision), "output_waiting", now(), "action-output"))
    db.conn.commit()
    raw = SCIENTIFIC if semantic else {"verdict": "reject"}
    sent = _mock_send(monkeypatch, [raw])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="pending-output-fixture", budget_microusd=100_000):
        with job_scope(db, "action-output"):
            _job(db, "model-output")
            if source_section:
                db.execute("UPDATE jobs SET paper_id='p',kind='atomize',phase='p1a',payload=? WHERE job_id='model-output'",
                           (json.dumps({"section_id": source_section}),))
                db.conn.commit()
            if semantic:
                client.complete_json("Frozen analysis", "Frozen materials", job_id="model-output",
                                     kind="fixture_output", output_contract=_contract())
                record_semantic_failure(db.conn, client.last_call_id,
                                        FrameworkError("reference_mismatch", "The response references the wrong frozen version"),
                                        "fixture.reference/v1")
            else:
                with pytest.raises(OutputIssue):
                    client.complete_json("Frozen analysis", "Frozen materials", job_id="model-output",
                                         kind="fixture_output", output_contract=_contract())
    return client, client.last_call_id, sent


def _source_hits(db):
    ensure_scout(db)
    for identity in ("source-a", "source-b"):
        db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,"
                   "dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (identity, "fixture-query", "fixture", identity, "A distinct source " + identity, "Fixture", "2026",
                    "https://example.invalid/" + identity, "A bounded observation.", "reference", identity, now()))
    db.conn.commit()


@pytest.mark.parametrize("semantic", [False, True])
def test_pending_review_is_read_only_and_blocks_repurchase_without_blocking_another_candidate(research, monkeypatch, semantic):
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    other = service.create_version(idea_request(contract, artifact="idea-b", key="different-candidate",
        payload={**first["payload"], "mechanism": "Compare the independent contrast using a prespecified matched design."}))
    decision = _review_decision(research, first)
    _, operation_id, sent = _record_failure(research, monkeypatch, decision, semantic=semantic)
    before, changes = list(db.conn.iterdump()), db.conn.total_changes
    with sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True) as read_conn:
        waiting = pending_outputs(read_conn)
        observation = snapshot(read_conn, budget_microusd=100_000)
        offers = offers_from_view(observation)
        assert read_conn.total_changes == 0
    assert list(db.conn.iterdump()) == before and db.conn.total_changes == changes
    assert len(waiting) == 1 and waiting[0]["operation_id"] == operation_id
    assert waiting[0]["status"] == "blocked" and waiting[0]["origin_job_id"] == "model-output"
    blocked = next(item for item in offers if item.action == "review_version" and item.target_version == first["version_id"])
    independent = next(item for item in offers if item.action == "review_version" and item.target_version == other["version_id"])
    assert not blocked.enabled and "original_output_contract_blocked" in blocked.blocking_reasons
    assert independent.enabled and independent_output_work(observation)
    for approach in ("Use a different strategy to repeat the original review.", "Reword the request to get a new verdict."):
        with pytest.raises(FrameworkError) as failure:
            compile_selection(blocked, OfferSelection(offer_id=blocked.offer_id, reason=approach,
                research_task={"purpose": "Recheck the same unchanged candidate.", "approach": approach}))
        assert failure.value.code == "invalid_offer"
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1


def test_generic_search_inspection_and_assessment_do_not_count_as_independent_work(research, monkeypatch):
    db = research[0]
    db.execute("UPDATE sections SET atomized=1")
    db.conn.commit()
    observation = view(research)
    offers = offers_from_view(observation)
    selected = author_selection(observation, offers)
    decision = compile_selection(next(item for item in offers if item.offer_id == selected.offer_id), selected).model_dump(mode="json")
    _record_failure(research, monkeypatch, decision)
    blocked = snapshot(db.conn, budget_microusd=100_000)
    assert {"seek_evidence", "inspect", "assess_evidence"} <= {item.action for item in offers_from_view(blocked) if item.enabled}
    assert not independent_output_work(blocked)
    _source_hits(db)
    assert independent_output_work(snapshot(db.conn, budget_microusd=100_000))
    db.execute("UPDATE scout_hits SET admission_status='done'")
    db.conn.commit()
    assert not independent_output_work(snapshot(db.conn, budget_microusd=100_000))


@pytest.mark.parametrize("entry", ["whole_source", "multiple_sections"])
def test_failed_source_child_blocks_same_section_across_entrypoints_but_leaves_other_sections_and_sources(research, monkeypatch, entry):
    db, _, contract = research
    for identity, ordinal in (("s2", 2), ("s3", 3)):
        db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                   (identity, "p", ordinal, "Independent section", "A different bounded observation.", identity + "-hash", now()))
    db.conn.commit()
    _source_hits(db)
    observation = view(research)
    offers = offers_from_view(observation)
    offer = next(item for item in offers if item.action == "admit_evidence" and (
        item.parameters.get("hit_id") == "source-a" if entry == "whole_source" else item.parameters.get("section_ids") == ["s"]))
    decision = compile_selection(offer, OfferSelection(offer_id=offer.offer_id,
        reason="Admit this exact source body.", research_task={"purpose": "Extract the declared source content."})).model_dump(mode="json")
    if entry == "multiple_sections":
        decision["parameters"]["section_ids"] = ["s", "s2"]
    _, operation_id, sent = _record_failure(research, monkeypatch, decision, source_section="s")
    observation = snapshot(db.conn, budget_microusd=100_000)
    waiting = observation["output_pending"]
    assert waiting[0]["operation_id"] == operation_id
    assert waiting[0]["failed_source"] == {"paper_id": "p", "section_ids": ["s"]}
    offers = offers_from_view(observation)
    sections = {item.parameters["section_ids"][0]: item for item in offers
                if item.action == "admit_evidence" and item.parameters.get("paper_id") == "p"}
    assert "original_output_contract_blocked" in sections["s"].blocking_reasons
    assert sections["s2"].enabled and sections["s3"].enabled
    other = next(item for item in offers if item.action == "admit_evidence" and item.parameters.get("hit_id") == "source-b")
    assert other.enabled and independent_output_work(observation)
    if entry == "whole_source":
        same = next(item for item in offers if item.action == "admit_evidence" and item.parameters.get("hit_id") == "source-a")
        assert "original_output_contract_blocked" in same.blocking_reasons
    assert len(sent) == 1


@pytest.mark.parametrize("terminal", ["done", "done_recovered", "stale"])
def test_finished_action_does_not_remain_in_pending_menu_but_original_failure_is_preserved(research, monkeypatch, terminal):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    _, operation_id, _ = _record_failure(research, monkeypatch, _review_decision(research, version))
    assert pending_outputs(db.conn)
    failure = dict(db.fetchone("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (operation_id,)))
    db.execute("UPDATE policy_steps SET status=? WHERE step_id='blocked-step'", (terminal,))
    db.conn.commit()
    assert pending_outputs(db.conn) == []
    assert dict(db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (failure["processing_id"],))) == failure


def test_marking_a_job_done_does_not_resolve_its_contract_failure(research, monkeypatch):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    _record_failure(research, monkeypatch, _review_decision(research, version))
    db.execute("UPDATE jobs SET status='done' WHERE job_id IN ('model-output','action-output')")
    db.conn.commit()
    assert pending_outputs(db.conn)[0]["status"] == "blocked"


@pytest.mark.parametrize("change,reason", [("head", "target_version_changed"), ("contract", "topic_contract_changed")])
def test_obsolete_pending_output_is_preserved_as_stale_without_blocking_current_work(research, monkeypatch, change, reason):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    _, operation_id, sent = _record_failure(research, monkeypatch, _review_decision(research, version))
    original_raw = dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (operation_id,)))
    original_error = dict(db.fetchone("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (operation_id,)))
    if change == "head":
        revised = service.create_version(idea_request(contract, head=version["version_id"], key="human-scientific-revision",
            payload={**version["payload"], "falsifier": "The prespecified paired contrast is absent in the independent units."}))
    else:
        questions = contract["payload"]["questions"]
        service.register_contract({**contract["payload"], "topic": "A revised scientific question",
                                   "rq_ids": [item["rq_id"] for item in questions],
                                   "research_questions": [item["question"] for item in questions]},
                                  expected_version=contract["version_id"])
    before, changes = list(db.conn.iterdump()), db.conn.total_changes
    waiting = pending_outputs(db.conn)
    assert waiting[0]["status"] == "stale" and reason in waiting[0]["stale_reasons"]
    assert waiting[0]["operation_id"] == operation_id
    assert list(db.conn.iterdump()) == before and db.conn.total_changes == changes
    if change == "head":
        offers = offers_from_view(snapshot(db.conn, budget_microusd=100_000))
        target = next(item for item in offers if item.action == "review_version" and item.target_version == revised["version_id"])
        assert target.enabled and "original_output_contract_blocked" not in target.blocking_reasons
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (operation_id,))) == original_raw
    assert dict(db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (original_error["processing_id"],))) == original_error
    assert len(sent) == 1


def test_pending_author_does_not_authorize_mutating_its_parent_but_other_candidates_continue(research, monkeypatch):
    db, service, contract = research
    parent = service.create_version(idea_request(contract))
    approve(db, service, parent)
    service.promote(promotion(service, parent))
    other = service.create_version(idea_request(contract, artifact="idea-independent", key="independent",
        payload={**parent["payload"], "mechanism": "Measure a separately specified independent contrast."}))
    observation = view(research)
    method = next(item for item in offers_from_view(observation)
                  if item.action == "author_artifact" and item.artifact_kind == "method" and parent["version_id"] in item.parent_versions)
    problem = next(alias for alias, item in method.catalog.items() if item["kind"] == "problem")
    evidence = next(alias for alias, item in method.catalog.items() if item["kind"] == "evidence")
    decision = compile_selection(method, OfferSelection(offer_id=method.offer_id,
        reason="Develop the method for the selected eligible parent.", research_task={
            "problem_refs": [problem], "evidence_refs": [evidence], "change": "Specify an independently testable method.",
            "expected_information": "Resolve the prospective design choices.", "approach": "Prespecify the matched comparison."})).model_dump(mode="json")
    _record_failure(research, monkeypatch, decision)
    offers = offers_from_view(snapshot(db.conn, budget_microusd=100_000))
    parent_mutations = [item for item in offers if item.action == "author_artifact" and item.target_version == parent["version_id"]]
    assert parent_mutations and all("original_output_contract_blocked" in item.blocking_reasons for item in parent_mutations)
    assert any(item.enabled for item in offers if item.action == "inspect" and item.target_version == parent["version_id"])
    assert any(item.enabled for item in offers if item.action == "review_version" and item.target_version == other["version_id"])
    revised = service.create_version(idea_request(contract, head=parent["version_id"], key="explicit-human-revision",
        payload={**parent["payload"], "prediction": "The newly specified contrast has a distinct prospective prediction."}))
    assert revised["version_id"] != parent["version_id"]
    waiting = pending_outputs(db.conn)
    assert waiting[0]["status"] == "stale" and "parent_version_changed" in waiting[0]["stale_reasons"]


def test_an_independent_eligible_proposal_can_finish_while_another_candidate_output_is_blocked(research, monkeypatch):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    method = make_version(service, contract, "method", {"title": "Prespecified comparison",
        "steps": ["Measure independent units."], "validation": ["Compare the prespecified measurements."],
        "required_evidence": ["e1"]}, [idea["version_id"]])
    approve(db, service, method)
    proposal = make_version(service, contract, "proposal", {"title": "A bounded design",
        "problem": "The contrast has not been measured.", "gap": "Its empirical effect is unknown.",
        "idea": "Measure a bounded contrast.", "method": ["Measure independent units."],
        "validation": ["Report all prespecified observations."], "rq_coverage": {"rq-1": "direct"}},
        [method["version_id"]])
    approve(db, service, proposal)
    other = service.create_version(idea_request(contract, artifact="idea-other", key="other",
        payload={**idea["payload"], "mechanism": "A different candidate uses a separately stated contrast."}))
    _record_failure(research, monkeypatch, _review_decision(research, other))
    observation = snapshot(db.conn, budget_microusd=100_000)
    # Limit this read-only permission projection to finishing/inspection so an
    # unrelated author or source offer cannot make the assertion pass.
    observation["mandate"] = {**observation["mandate"], "allowed_actions": ["conclude", "inspect", "seek_evidence"]}
    finish = next(item for item in offers_from_view(observation)
                  if item.action == "conclude" and item.operation == "design_ready" and item.target_version == proposal["version_id"])
    assert finish.enabled and independent_output_work(observation)
    same_chain = deepcopy(observation)
    same_chain["output_pending"][0]["decision"]["target_version"] = idea["version_id"]
    assert not independent_output_work(same_chain)
