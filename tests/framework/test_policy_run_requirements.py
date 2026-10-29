"""Read-only workflow proofs from actual Policy/search/audit records, no live calls."""
from __future__ import annotations

import json
import sqlite3
from copy import deepcopy

import httpx
import pytest

from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1b.search import ArxivSearchClient
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.runner import ScoutRunner
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offer_integration import prepare, SearchResponse, SearchDispositionPolicy, TOPIC
from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy


class NoHits(SearchResponse):
    def search(self, query, *, max_results=None, exclude_title=None):
        self.requests.append(query)
        return []


def choose(observation):
    requirement = observation["run_requirements"]
    if not requirement["search_completed"]:
        problem = next(p for p in observation["problems"] if p.get("family_id") == "topic")
        return decision_for(observation, "seek_evidence", problem_ids=[problem["problem_id"]],
            proposed_change="Read bounded supplementary references to inform this question.",
            parameters={"queries": ["reserve allocation missed demand"], "max_results": 2})
    return decision_for(observation, "conclude", parameters={"status": "inconclusive",
        "scope": "Only the completed bounded search is covered.",
        "limitations": ["No source body or empirical result was obtained."],
        "alternatives": ["Ask for a source or use a separately justified query."],
        "reopen_conditions": ["New source material is available."]})


@pytest.fixture
def searched(tmp_path):
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    source = NoHits()
    result, _ = run_policy(db, ObservingPolicy(choose), steps=1, scout_search=source)
    assert len(source.requests) == 1
    assert result["run_requirements"]["search_completed"]
    try:
        yield db, PolicyScienceService(db.conn).mandate()
    finally:
        db.close()


def test_disabled_requirement_and_missing_schema_are_pure_reads():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA query_only=ON")
    try:
        before = conn.total_changes
        default = completion(conn, {})
        assert default["completed"] and default["status"] == "not_required"
        required = completion(conn, {"require_supplementary_search": True, "mandate_version": "missing"})
        assert not required["completed"] and required["blocking_reasons"] == ["run_requirement_mandate_stale"]
        assert conn.total_changes == before
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    finally:
        conn.close()


def test_zero_hits_is_search_completion_not_a_disposition_and_claim_cannot_close_it(searched):
    db, mandate = searched
    original = completion(db.conn, mandate, mode="fake")
    assert original["search_completed"] and not original["completed"]
    assert original["searches"][0]["works"] == [] and original["searches"][0]["fixture"]
    claim = {"search_job_id": original["searches"][0]["job_id"], "outcome": "no_hits",
             "reason": "The bounded response contained no references.", "source_ids": []}
    forged = completion(db.conn, mandate, mode="fake", dispositions=[claim], job_id="invented")
    assert not forged["completed"] and "search_disposition_unverified" in forged["blocking_reasons"]
    # A caller cannot disable a frozen human requirement by supplying a changed copy.
    assert completion(db.conn, {**mandate, "require_supplementary_search": False}, mode="fake")["required"]


@pytest.mark.parametrize("defect", ["failed", "unknown", "missing_works", "response_errors", "unbound_parent", "old_contract", "old_mandate", "pretend_live"])
def test_failed_unbound_or_historical_search_does_not_complete_current_requirement(searched, defect):
    db, mandate = searched
    query = dict(db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
    if defect in {"failed", "unknown"}:
        db.execute("UPDATE jobs SET status=?,error=? WHERE job_id=?", (defect, defect, query["job_id"]))
    elif defect in {"missing_works", "response_errors"}:
        response = json.loads(query["result"])
        if defect == "missing_works":
            del response["works"]
        else:
            response["errors"] = ["No verified search response"]
        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(response), query["job_id"]))
    elif defect == "unbound_parent":
        db.execute("UPDATE jobs SET parent_job_id=NULL WHERE job_id=?", (query["job_id"],))
    elif defect in {"old_contract", "old_mandate"}:
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='seek_evidence'"))
        decision = json.loads(step["decision_json"])
        decision["contract_version" if defect == "old_contract" else "mandate_version"] = "previous-version"
        # A self-consistent older decision is still not evidence for the current authorization.
        db.execute("UPDATE policy_steps SET decision_json=? WHERE step_id=?", (json.dumps(decision), step["step_id"]))
        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(decision), step["decision_job_id"]))
        action = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["action_job_id"],)))
        payload = {**json.loads(action["payload"]), "decision": decision}
        db.execute("UPDATE jobs SET payload=? WHERE job_id=?", (json.dumps(payload), action["job_id"]))
    db.conn.commit()
    result = completion(db.conn, mandate, mode="live" if defect == "pretend_live" else "fake")
    assert not result["search_completed"] and not result["completed"]


def test_audited_historical_disposition_is_read_only_and_audit_tamper_cannot_close(tmp_path):
    db, service, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    from edara.framework.research.policy import LEGACY_POLICY
    service.apply_review_policy(service.review_policy_preview(LEGACY_POLICY),
        idempotency_key="historical-audited-disposition", execution_context={"source":"test","actor":"fixture"})
    try:
        result, _ = run_policy(db, SearchDispositionPolicy(choose), steps=2, scout_search=NoHits())
        assert result["status"] == "inconclusive" and result["validation_complete"]
        mandate = PolicyScienceService(db.conn).mandate()
        before = db.conn.total_changes
        db.conn.execute("PRAGMA query_only=ON")
        observed = completion(db.conn, mandate, mode="fake")
        assert observed["completed"] and observed["accepted_dispositions"][0]["outcome"] == "no_hits"
        assert db.conn.total_changes == before
        db.conn.execute("PRAGMA query_only=OFF")
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='conclude'"))
        audit = {**json.loads(step["audit_json"]), "verdict": "reject"}
        db.execute("UPDATE policy_steps SET audit_json=? WHERE step_id=?", (json.dumps(audit), step["step_id"]))
        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(audit), step["audit_job_id"]))
        db.conn.commit()
        assert not completion(db.conn, mandate, mode="fake")["completed"]
    finally:
        db.close()


def test_same_workspace_successful_query_can_be_reused_without_fresh_transport(tmp_path):
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    source = NoHits()
    scout = ScoutRunner(db.path.parent, source, mode="fake", max_queries=1, max_results=2)
    try:
        scout.run(TOPIC, ["reserve allocation missed demand"])
        original = db.fetchone("SELECT job_id FROM jobs WHERE kind='scout_query'")["job_id"]
        mandate = PolicyScienceService(db.conn).mandate()
        # Discovery outside Policy is available input, but is not the requested Policy work.
        assert not completion(db.conn, mandate, mode="fake")["search_completed"]
        result, _ = run_policy(db, ObservingPolicy(choose), steps=1, scout_search=source)
        proof = result["run_requirements"]
        assert proof["search_completed"] and len(source.requests) == 1
        assert proof["searches"][0]["original_search_job_id"] == original
        assert proof["searches"][0]["job_id"] != original
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='scout_query'")["n"] == 2
    finally:
        scout.close()
        db.close()


@pytest.mark.parametrize("delivery", ["inline", "compact", "metadata", "correction"])
def test_live_proof_uses_actual_arxiv_transport_and_original_model_receipts(tmp_path, monkeypatch, delivery):
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-only-fixture")
    sent, requests = [], []
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Search results</title></feed>'
    def http(request):
        assert request.url.host == "export.arxiv.org"
        requests.append(str(request.url))
        return httpx.Response(200, content=atom, request=request)
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        sent.append(packet)
        if packet.get("protocol") in {"output-correction/v1", "output-correction/v2"}:
            response = deepcopy(packet["original_output"])
            response["research_task"]["max_results"] = 2
        elif "offers" not in packet:
            response = {"verdict": "approve", "reason": "The exact bounded search and its no-hit disposition are reflected without scientific acceptance."}
        else:
            requirements = packet["observation"]["run_requirements"]
            if not requirements["search_completed"]:
                offer = next(o for o in packet["offers"] if o["action"] == "seek_evidence" and o["enabled"])
                problem = next(key for key, ref in packet["references"].items() if ref["kind"] == "problem")
                task = {"problem_refs": [problem], "expected_information": "Determine whether source references are returned.",
                        "approach": "Read bounded supplementary metadata.", "queries": ["低概率 资源分配"],
                        "max_results": 0 if delivery == "correction" else 2}
            else:
                assert not requirements["completed"] and requirements["blocking_reasons"] == ["search_disposition_required"]
                offer = next(o for o in packet["offers"] if o["action"] == "conclude" and o["operation"] == "inconclusive" and o["enabled"])
                search = next(key for key, ref in packet["references"].items() if ref["kind"] == "search")
                task = {"scope": "Only the completed bounded search is covered.",
                        "limitations": ["A zero-hit response cannot establish scientific absence."],
                        "alternatives": ["Request source material."],
                        "search_dispositions": [{"search_ref": search, "outcome": "no_hits", "reason": "The actual valid Atom responses returned no references.", "source_refs": []}]}
            response = {"offer_id": offer["offer_id"], "reason": "Resolve the observed supplementary-source requirement.", "research_task": task}
            if delivery == "metadata":
                response["packet_version"] = packet["packet_version"]
        return _raw(prepared, content=json.dumps(response, ensure_ascii=False))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    class InlinePolicy(PolicyModel):
        def select(self, offers, observation, *, repair_error=None, job_id=None):
            from edara.framework.policy.offers import PolicyOffer, OfferSelection, offer_to_decision
            from edara.framework.execution.correction import complete_validated
            from tests.framework.test_policy_selection_packet import _inline
            frozen = [PolicyOffer.model_validate(item) for item in offers]
            def validate(value):
                selection = OfferSelection.model_validate(value)
                chosen = next(item for item in frozen if item.offer_id == selection.offer_id)
                offer_to_decision(chosen, selection)
                return selection
            return complete_validated(self.client, "Historical inline fixture Policy packet.",
                json.dumps(_inline(frozen, observation, repair_error), ensure_ascii=False, sort_keys=True),
                job_id=job_id, kind="policy_selection", validator=validate)
    model = (InlinePolicy if delivery == "inline" else PolicyModel)(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy"))
    search = ArxivSearchClient(transport=httpx.MockTransport(http), min_interval_seconds=0)
    try:
        result = PolicyLoop(db.path.parent, model, Dispatcher(db.path.parent, mode="live", scout_search=search),
                            mode="live", audit_model=model, budget_microusd=100_000,
                            config={"policy_model_config": profile.model_dump(mode="json")}).run()
        assert result["status"] == "inconclusive", result
        assert result["validation_complete"] and len(sent) == (4 if delivery == "correction" else 3) and requests
        mandate = PolicyScienceService(db.conn).mandate()
        proof = completion(db.conn, mandate, mode="live")
        assert proof["completed"] and not proof["searches"][0]["fixture"]
        if delivery != "inline":
            decision_job = db.fetchone("SELECT payload FROM jobs WHERE kind='policy' ORDER BY rowid LIMIT 1")
            assert sent[0]["observation"] != json.loads(decision_job["payload"])["observation"]
        before = db.conn.total_changes
        calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
        db.conn.execute("PRAGMA query_only=ON")
        assert completion(db.conn, mandate, mode="live") == proof
        assert db.conn.total_changes == before and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls
        db.conn.execute("PRAGMA query_only=OFF")
        if delivery == "compact":
            step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='seek_evidence'"))
            decision_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
            call = db.fetchone("SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'", (step["decision_job_id"],))
            for defect in ("full_observation", "offer_binding", "compiled_decision", "missing_processing"):
                db.conn.execute("SAVEPOINT corrupted_fixture")
                try:
                    if defect == "full_observation":
                        payload = json.loads(decision_job["payload"])
                        payload["observation"]["research"]["topic_contract"]["payload"]["topic"] += " altered after dispatch"
                        db.execute("UPDATE jobs SET payload=? WHERE job_id=?", (json.dumps(payload), decision_job["job_id"]))
                    elif defect == "offer_binding":
                        changed = json.loads(step["offer_json"])
                        changed["summary"] += " altered while retaining the original offer ID"
                        db.execute("UPDATE policy_steps SET offer_json=? WHERE step_id=?", (json.dumps(changed), step["step_id"]))
                    elif defect == "compiled_decision":
                        changed = json.loads(decision_job["result"])
                        changed["reason"] = "A changed decision must not borrow the original receipt."
                        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(changed), decision_job["job_id"]))
                    else:
                        db.execute("DROP TRIGGER immutable_execution_processing_delete")
                        db.execute("DELETE FROM execution_processing WHERE operation_id=? AND processor_version LIKE 'structured-output-processing/%'", (call["call_id"],))
                    changes = db.conn.total_changes
                    refused = completion(db.conn, mandate, mode="live")
                    assert not refused["search_completed"] and not refused["completed"], defect
                    assert db.conn.total_changes == changes
                finally:
                    db.conn.execute("ROLLBACK TO corrupted_fixture")
                    db.conn.execute("RELEASE corrupted_fixture")
            assert completion(db.conn, mandate, mode="live") == proof
        receipts = proof["searches"][0]["transport_receipts"]
        assert receipts and all(r["parse_status"] == "valid_atom" for r in receipts)
        query = dict(db.fetchone("SELECT * FROM jobs WHERE kind='scout_query'"))
        response = {**json.loads(query["result"]), "transport_receipts": []}
        db.execute("UPDATE jobs SET result=? WHERE job_id=?", (json.dumps(response), query["job_id"]))
        db.conn.commit()
        assert not completion(db.conn, mandate, mode="live")["search_completed"]
    finally:
        db.close()
