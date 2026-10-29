"""Offline topic-to-Proposal with real Policy/R1/R2 and material-based replies.

Provider responses are synthetic fixtures. Completing the engineering pipeline
does not establish the truth of the fixture's prospective research claims.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import urllib.request

import httpx

from edara.framework.execution.operations import OperationService
from edara.framework.execution.store import digest
from edara.framework.p1a.client import LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from edara.framework.p1b.search import ArxivSearchClient
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import PolicyOffer
from edara.framework.policy.selection_packet import selection_packet
from edara.framework.research.reviews import Reviewer
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offer_integration import (
    ContrastAuthor, ContrastReviewer, EvidenceResponse, choose_work, prepare,
)
from tests.framework.test_policy_research_loop import TracingDispatcher, selection_for


class MaterialPolicy(PolicyModel):
    """Map a frozen observed scientific state to the fixture's public task."""
    def __init__(self, client):
        super().__init__(client)
        self.responses = {}
        self.requirement_states = []

    def select(self, offers, observation, *, repair_error=None, job_id=None):
        choice = choose_work(observation, repair_partial=True)
        selected = selection_for(offers, choice).model_dump(mode="json")
        requirements = observation["run_requirements"]
        self.requirement_states.append(deepcopy(requirements))
        if choice["action"] == "conclude":
            assert requirements["required"] and requirements["search_completed"] and not requirements["completed"]
            assert "search_disposition_required" in requirements["blocking_reasons"]
            chosen = next(item for item in offers if item["offer_id"] == selected["offer_id"])
            aliases = {entry["id"]: alias for alias, entry in chosen["catalog"].items()}
            sources = [hit["hit_id"] for hit in observation["literature_hits"] if hit["source"] != "uploads"]
            assert sources
            selected["research_task"]["search_dispositions"] = [{
                "search_ref": aliases[search["job_id"]], "outcome": "sources_selected",
                "source_refs": [aliases[identity] for identity in sources],
                "reason": "Select the returned reference for follow-up reading; the current prospective design relies on the admitted seed, not metadata as evidence."
            } for search in requirements["searches"]]
        packet = selection_packet([PolicyOffer.model_validate(item) for item in offers], observation, repair_error)
        self.responses[digest(packet)] = {"selection": selected, "action": choice["action"]}
        return super().select(offers, observation, repair_error=repair_error, job_id=job_id)


def test_topic_to_proposal_retains_corrections_and_scientific_rejection(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("An offline fixture cannot contact an HTTP endpoint")
    # Preserve actual Client.get / search parsing and receipt creation. Only
    # external transports are fixtures; accidental real transports cannot send.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_network)
    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    db, science, boot = prepare(tmp_path, require_supplementary_search=True)
    budget = 20_000_000
    profile = _profile().model_copy(update={"context_window": 1_000_000})
    author_fixture, assessor_fixture = ContrastAuthor(db), EvidenceResponse(db)
    reviewer_fixture = ContrastReviewer(db, partial_reserve=True)
    sent, search_http, disposition_audits = [], [], []
    policy = MaterialPolicy(LiveModelClient(db, profile, budget_microusd=budget, phase="policy"))

    search_body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2601.00001v1</id><title>Resource allocation under infrequent demand: a synthetic metadata fixture</title>
<summary>Prospective reserve allocation and measurement assumptions require independent source reading; this metadata establishes no empirical effect.</summary>
<published>2026-01-01</published><author><name>Offline fixture</name></author></entry></feed>'''
    def search_response(request):
        assert request.method == "GET" and request.url.host == "export.arxiv.org"
        assert request.url.path == "/api/query" and request.url.params["max_results"] == "2"
        search_http.append(request)
        return httpx.Response(200, content=search_body)
    search = ArxivSearchClient(transport=httpx.MockTransport(search_response), min_interval_seconds=0)

    def experiment(packet, *, corrected):
        # The fixture author chooses the declared reference in its own separate
        # correction response; the program never guesses a matching label.
        return {"hypothesis": "Changing the resource rule would change the prospective missed-demand contrast.",
            "manipulation": "Vary reserved capacity while holding the total resource budget fixed.",
            "primary_rq_id": packet["topic"]["required_rq_ids"][0],
            "factors": [{"name": "Allocation rule", "levels": ["fixed", "reserve"]}],
            "conditions": [{"label": "Fixed allocation", "factor_levels": {"Allocation rule": "fixed"}},
                           {"label": "Reserve allocation", "factor_levels": {"Allocation rule": "reserve"}}],
            "baseline": ["Fixed allocation" if corrected else "Fixed allocation comparator under the same total resource budget"],
            "primary_outcome": "Missed demand under a prospective allocation rule",
            "data": ["Prospective scenario cases; no empirical trial has been executed."], "repetitions": 5,
            "analysis_unit": "One prospective allocation case", "resource_envelope": "A bounded offline design, pending independently reviewed Method and execution authorization."}

    def reply(packet, *, correction=None):
        corrected = correction is not None
        if "offers" in packet:
            selected = policy.responses[digest(packet)]
            result = deepcopy(selected["selection"])
            if selected["action"] == "seek_evidence" and not corrected:
                result["research_task"]["max_results"] = 0
            return "policy_selection", result
        if packet.get("protocol", "").startswith("semantic-policy-audit/"):
            if packet["action"]["action"] == "conclude":
                dispositions = packet["action"]["parameters"]["search_dispositions"]
                assert dispositions and packet["run_requirements"]["search_completed"]
                assert not packet["run_requirements"]["completed"]
                for disposition in dispositions:
                    reference = packet["references"][disposition["search_job_id"]]
                    assert reference["kind"] == "search"
                    material = reference["material"]
                    assert material["works"] and material["audit_material"] == "complete_saved_query_metadata"
                    assert all(packet["references"][alias]["kind"] == "source" for alias in disposition["source_ids"])
                    returned_titles = {work["title"] for work in material["works"]}
                    assert all(packet["references"][alias]["label"] in returned_titles for alias in disposition["source_ids"])
                disposition_audits.append(deepcopy(dispositions))
            return "policy_audit", {"verdict": "approve", "risk": "medium",
                "reason": "The exact prospective task stays within the supplied stage, evidence and unresolved limits.",
                "required_changes": [], "prerequisites": [], "output_requirements": [], "carried_limits": [],
                "progress_assessments": [], **({"prior_fulfillment": {}} if packet["action"]["action"] == "conclude" else {})}
        if packet.get("role") in {"reviewer", "arbiter"}:
            return "research_" + packet["role"], reviewer_fixture.response(packet)
        if "section_text" in packet:
            return "atomize", heuristic_fake_atomizer(json.dumps(packet))
        if "atoms" in packet and "statements" in packet:
            return "link", heuristic_fake_linker(json.dumps(packet))
        if "output_schema" in packet and "upstream" in packet:
            result = author_fixture.response(packet)
            kind = "idea" if packet["materials"] else "proposal" if any(
                item["kind"] == "method" for item in packet["upstream"]) else "method"
            if kind == "idea":
                result["author_contract_version"] = packet["author_contract_version"]
            if kind == "idea" and packet.get("target") is None and "Vary reserved capacity" in result["mechanism"]:
                result["experiment"] = experiment(packet, corrected=corrected)
                if corrected:
                    previous = correction["previous_output"]
                    if previous["experiment"]["baseline"] != ["Fixed allocation"]:
                        # A fixed unsuccessful draft response repairs the label
                        # but omits another required field. This is selected by
                        # the incoming draft, not a call/attempt counter.
                        result.pop("falsifier")
                    else:
                        assert "falsifier" not in previous
                        result["experiment"]["baseline"] = deepcopy(previous["experiment"]["baseline"])
            if kind == "method" and not corrected:
                result.pop("validation")
            return "policy_author_" + kind, result
        if "problems" in packet and "evidence" in packet:
            return "policy_evidence_assessment", assessor_fixture.response(packet)
        raise AssertionError("Unexpected scientific packet: " + str(sorted(packet)))

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        correction = packet.get("protocol") in {"output-correction/v1", "output-correction/v2"}
        original = json.loads(packet["original_request"]["user"]) if correction else packet
        role, output = reply(original, correction=packet if correction else None)
        if correction:
            output.update({key: packet[key] for key in ("protocol", "origin_operation_id", "correction_number")})
        sent.append({"role": role, "correction": correction, "packet": packet, "output": deepcopy(output)})
        return _raw(prepared, content=json.dumps(output), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    review_profiles = [profile.model_copy(update={"profile_id": "offline-review-" + str(index)}) for index in range(4)]
    suite = [Reviewer("offline-reviewer-" + str(index), configured.model_family,
        hashlib.sha256(json.dumps(configured.model_dump(mode="json"), sort_keys=True).encode()).hexdigest(),
        LiveModelClient(db, configured, budget_microusd=budget, phase="research"))
        for index, configured in enumerate(review_profiles)]
    author = LiveModelClient(db, profile, budget_microusd=budget, phase="author")
    dispatcher = TracingDispatcher(db.path.parent, mode="live", scout_search=search,
        p2_clients={"idea": author, "method": author}, p3_editor=author,
        admission_mode="live", admission_model_config=profile.model_dump(mode="json"),
        evidence_assessor=LiveModelClient(db, profile, budget_microusd=budget, phase="assess"),
        reviewers=suite[:3], arbiter=suite[3])
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live",
        budget_microusd=budget, audit_model=PolicyModel(LiveModelClient(db, profile, budget_microusd=budget, phase="audit")),
        config={"fixture_profiles": [item.model_dump(mode="json") for item in [profile, *review_profiles]],
                "supplement_source": "arxiv"})
    try:
        result = loop.run()
        assert result["status"] == "proposal_reviewed", result
        corrections = [item for item in sent if item["correction"]]
        assert [item["role"] for item in corrections] == ["policy_selection", "policy_author_idea", "policy_author_idea", "policy_author_method"]
        assert all(item["role"] not in {"research_reviewer", "research_arbiter", "policy_audit"} for item in corrections)
        assert len({item["packet"]["origin_operation_id"] for item in corrections}) == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")["n"] == 4
        for item in corrections:
            assert item["packet"]["protocol"] == "output-correction/v2"
            for key in ("protocol", "origin_operation_id", "correction_number"):
                assert item["output"][key] == item["packet"][key]
        first_idea, final_idea = [item for item in corrections if item["role"] == "policy_author_idea"]
        assert first_idea["packet"]["correction_number"] == 1 and final_idea["packet"]["correction_number"] == 2
        original_draft = first_idea["packet"]["original_output"]
        assert original_draft["author_contract_version"] == "idea-evidence/v1"
        assert original_draft["experiment"]["baseline"] == ["Fixed allocation comparator under the same total resource budget"]
        assert final_idea["packet"]["original_output"] == original_draft
        assert first_idea["output"]["experiment"]["baseline"] == ["Fixed allocation"] and "falsifier" not in first_idea["output"]
        echoes = {"author_contract_version", "protocol", "origin_operation_id", "correction_number"}
        first_payload = {key: value for key, value in first_idea["output"].items() if key not in echoes}
        assert final_idea["packet"]["previous_output"] == first_payload
        assert not echoes & set(final_idea["packet"]["previous_output"])
        assert "falsifier" in json.dumps(final_idea["packet"]["diagnostics"])
        assert all(item["output"]["author_contract_version"] == "idea-evidence/v1" for item in (first_idea, final_idea))
        expected_draft = deepcopy({key: value for key, value in original_draft.items() if key not in echoes})
        expected_draft["experiment"]["baseline"] = ["Fixed allocation"]
        assert {key: value for key, value in final_idea["output"].items() if key not in echoes} == expected_draft
        children = [dict(row) for row in db.fetchall("SELECT o.operation_id,o.request_json FROM execution_operations o "
            "JOIN calls c ON c.call_id=o.operation_id WHERE c.kind='output_correction'")]
        for item in (first_idea, final_idea):
            child = next(child for child in children if json.loads(json.loads(child["request_json"])["user"]) == item["packet"])
            assert OperationService(db.conn).saved_result(child["operation_id"])["result"] == item["output"]
        origin = OperationService(db.conn).get(first_idea["packet"]["origin_operation_id"])
        assert OperationService(db.conn).saved_result(origin["operation_id"])["result"] == original_draft
        steps = db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? ORDER BY step", (loop.run_id,))
        assert all(step["status"] == "done" for step in steps)
        assert [item["action"] for item in dispatcher.dispatched][:3] == ["seek_evidence", "admit_evidence", "assess_evidence"]
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='idea'")["n"] == 3
        rejected = db.fetchall("SELECT * FROM research_review_attempts WHERE role='reviewer' AND result_json LIKE '%partial%'")
        assert len(rejected) == 1 and len({item["bundle_id"] for item in rejected}) == 1
        old_bundle = rejected[0]["bundle_id"]
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_attempts WHERE bundle_id=?", (old_bundle,))["n"] == 1
        # Lightweight policy reviews each Idea/Method once and the Proposal three times.
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_reviewer'")["n"] == 7
        current = science.snapshot()
        assert {item["kind"] for item in current["artifacts"]} == {"idea", "method", "proposal"}
        assert all(item["eligibility"]["qualification"] == "eligible" for item in current["artifacts"])
        conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions ORDER BY rowid DESC LIMIT 1")["data_json"])
        assert conclusion["status"] == "proposal_reviewed" and conclusion["empirically_validated"] is False
        assert conclusion["design_qualification"] == "eligible"
        assert conclusion["handoff"] is None
        assert result["validation_complete"] is True and result["run_requirements"]["completed"] is True
        requirements = conclusion["run_requirements"]
        assert requirements["required"] and requirements["search_completed"] and requirements["completed"]
        assert len(requirements["searches"]) == len(requirements["accepted_dispositions"]) == len(search_http) == 2
        # The lightweight delivery verifies saved search receipts without another paid Audit.
        assert disposition_audits == []
        search_proofs = {proof["job_id"]: proof for proof in requirements["searches"]}
        for disposition in requirements["accepted_dispositions"]:
            proof = search_proofs[disposition["search_job_id"]]
            assert disposition["outcome"] == "sources_selected" and disposition["source_ids"]
            assert set(disposition["source_ids"]) <= set(proof["hit_ids"])
        assert any(state["search_completed"] and not state["completed"] and
                   "search_disposition_required" in state["blocking_reasons"] for state in policy.requirement_states)
        for proof in requirements["searches"]:
            assert proof["mode"] == "live" and proof["fixture"] is False
            assert proof["source"]["provider"] == "edara.framework.p1b.search.ArxivSearchClient"
            assert proof["works"] and all(work["source"] == "arxiv" for work in proof["works"])
            assert len(proof["transport_receipts"]) == 1
            wire = proof["transport_receipts"][0]
            assert wire["status_code"] == 200 and wire["parse_status"] == "valid_atom"
            assert wire["response_sha256"] == hashlib.sha256(search_body).hexdigest()
            assert wire["response_bytes"] == len(search_body)
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")["n"] == 0
        for row in db.fetchall("SELECT operation_id,result_json FROM execution_processing WHERE processor_version LIKE 'output-correction/%' AND status='valid'"):
            correction = json.loads(row["result_json"])
            original = OperationService(db.conn).get(row["operation_id"])
            assert correction["scientific_content_equal"] is False
            assert correction["correction_operation_id"] != row["operation_id"]
            assert original["raw"] and len(original["attempts"]) == 1
            assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE operation_id=? AND status='invalid'", (row["operation_id"],))["n"] >= 1
        for quote in db.fetchall("SELECT e.quote,s.text FROM evidence e JOIN sections s ON s.section_id=e.section_id WHERE e.status='admitted'"):
            assert quote["quote"] in quote["text"]
    finally:
        loop.db.close()
        db.close()
