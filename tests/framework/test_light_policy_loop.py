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
import pytest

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
from tests.framework.test_policy_research_loop import TracingDispatcher, selection_for, decision_for


def choose_single_candidate_work(observation):
    """Choose from actual feedback, without requiring a synthetic second idea."""
    candidates = observation["candidates"]
    if not candidates:
        return choose_work(observation, repair_partial=True)
    candidate = candidates[0]
    if candidate["eligibility"].get("review_bundle_id") is None:
        return decision_for(observation, "review_version", target=candidate)
    if candidate["eligibility"]["qualification"] == "ineligible":
        family = next(item["family_id"] for item in observation["families"]
                      if candidate["version_id"] in item["version_ids"])
        problem = next(item for item in observation["problems"]
                       if item.get("family_id") == family and item.get("criterion") == "rq:rq-1")
        return decision_for(observation, "author_artifact", target=candidate, artifact_kind="idea", family_id=family,
            problem_ids=[problem["problem_id"]], proposed_change="Specify paired observation units before comparing fixed resource budgets.")
    if observation["research"]["current_selection"] is None:
        assert candidate["eligibility"]["qualification"] == "eligible"
        return decision_for(observation, "select_candidate", target=candidate,
            reason="Advance the sole eligible candidate because its paired contrast answers the current question; retain its prospective limits.")
    common = {"problem_ids": [item["problem_id"] for item in observation["problems"] if item.get("family_id") == "topic"],
              "evidence_refs": [item["evidence_id"] for item in observation["evidence"]]}
    parent = candidate
    for kind in ("method", "proposal"):
        artifact = next((item for item in observation["research"]["artifacts"] if item["kind"] == kind), None)
        if artifact is None:
            return decision_for(observation, "author_artifact", artifact_kind=kind, parent_versions=[parent["version_id"]],
                **common, proposed_change="Make the qualified prospective allocation design explicit at the next stage.")
        if artifact["eligibility"].get("review_bundle_id") is None:
            return decision_for(observation, "review_version", target=artifact)
        parent = artifact
    return decision_for(observation, "conclude", target=parent, evidence_refs=common["evidence_refs"], parameters={
        "status": "proposal_reviewed", "scope": "A prospective design reviewed with unresolved limitations, not an empirical result.",
        "limitations": ["External responses are fixed offline fixtures."],
        "alternatives": ["Continue revising the reviewed design if a later execution mandate requires the open limitations to be resolved."],
        "reopen_conditions": ["New evidence or a changed design requires independent review."],
        "r5_todos": ["Design and independently qualify an ExperimentPlan before execution."]})


class LightMaterialPolicy(PolicyModel):
    """Map a frozen observed scientific state to the fixture's public task."""
    def __init__(self, client, *, selection_style="compact"):
        super().__init__(client)
        self.responses = {}
        self.requirement_states = []
        self.selection_style = selection_style

    def select(self, offers, observation, *, repair_error=None, job_id=None):
        choice = choose_single_candidate_work(observation)
        if self.selection_style == "routing_recovery":
            method = next((v for v in observation["research"]["artifacts"] if v["kind"] == "method"), None)
            if method and method["eligibility"]["qualification"] == "ineligible":
                unchanged = any(o.get("material_changes", {}).get("version_id") == method["version_id"]
                    and o.get("result", {}).get("author_result") == "unchanged" for o in observation.get("outcomes", []))
                idea = next(v for v in observation["research"]["artifacts"] if v["kind"] == "idea")
                choice = decision_for(observation, "author_artifact", target=method, artifact_kind="method",
                    parent_versions=[idea["version_id"]],
                    problem_ids=[p["problem_id"] for p in observation["problems"] if p.get("criterion") == "alignment"],
                    evidence_refs=[e["evidence_id"] for e in observation["evidence"]],
                    proposed_change="Use matched independent sampling" if unchanged else "Try the scoped review correction")
        if choice["action"] == "conclude":
            choice["parameters"]["status"] = "proposal_reviewed"
        selected = selection_for(offers, choice).model_dump(mode="json")
        if choice["action"] == "select_candidate":
            chosen = next(item for item in offers if item["offer_id"] == selected["offer_id"])
            alias = next(alias for alias, item in chosen["catalog"].items() if item["id"] == chosen["target_version"])
            if self.selection_style in {"compact", "routing_recovery"}:
                selected["research_task"] = {"limitations": "The reviewed idea is still prospective."}
            else:
                selected["research_task"] = {"comparison": [{"candidate_ref": alias,
                    "uncertainty": ["The paired contrast needs method-level operationalization."],
                    "notes": "This note belongs only to the selected candidate."}]}
        requirements = observation["run_requirements"]
        self.requirement_states.append(deepcopy(requirements))
        if choice["action"] == "conclude":
            # A normal delivery need not invent another route merely to finish.
            selected["research_task"].pop("alternatives", None)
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
            if self.selection_style == "grouped":
                group_refs = [alias for alias, entry in chosen["catalog"].items() if entry["kind"] == "search_group"]
                assert group_refs and requirements["disposition_coverage"]["remaining_queries"] == len(requirements["searches"])
                selected["research_task"]["search_dispositions"] = [{"search_refs": group_refs,
                    "outcome":"deferred", "source_refs":[],
                    "reason":"Retain these returned metadata results for later reading; the current design uses the already admitted seed evidence and makes no claim that unread sources are useless."}]
        packet = selection_packet([PolicyOffer.model_validate(item) for item in offers], observation, repair_error)
        assert selected["offer_id"] in {item["offer_id"] for item in packet["offers"] if item["enabled"]}
        def check_references(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in {"candidate_ref", "search_ref"}:
                        assert item in packet["references"]
                    elif key in {"evidence_refs", "problem_refs", "rq_refs", "source_refs", "search_refs"}:
                        assert set(item) <= set(packet["references"])
                    else:
                        check_references(item)
            elif isinstance(value, list):
                for item in value:
                    check_references(item)
        check_references(selected["research_task"])
        self.responses[digest(packet)] = {"selection": selected, "action": choice["action"]}
        return super().select(offers, observation, repair_error=repair_error, job_id=job_id)


@pytest.mark.parametrize("selection_style", ["compact", "candidate_notes", "routing_recovery", "grouped"])
def test_light_topic_to_reviewed_proposal_retains_corrections_and_core_rejection(tmp_path, monkeypatch, selection_style):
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
    policy = LightMaterialPolicy(LiveModelClient(db, profile, budget_microusd=budget, phase="policy"),
                                 selection_style=selection_style)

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
            if selection_style == "grouped" and selected["action"] == "conclude" and not corrected:
                result["research_task"]["search_dispositions"] = []
            return "policy_selection", result
        if packet.get("protocol", "").startswith("semantic-policy-audit/"):
            raise AssertionError("Ordinary lightweight work must not buy action audits")
        if packet.get("role") in {"reviewer", "arbiter"}:
            opinion = reviewer_fixture.response(packet)
            target = packet["packet"]["target"]
            if selection_style == "routing_recovery" and target["kind"] == "method" and not any(
                    "matched independent sampling" in line for line in target["payload"]["steps"]):
                opinion["items"]["alignment"] = {"verdict":"partial", "reason":"The comparison needs matched independent sampling.",
                    "evidence_ids":[],"required_changes":["Define matched independent sampling."]}
            if packet["packet"]["target"]["kind"] == "proposal":
                opinion["items"]["fidelity"] = {"verdict": "partial", "reason": "The exact design needs clearer limitations before execution.",
                    "evidence_ids": [], "required_changes": ["Make measurement limits explicit before execution."]}
            from edara.framework.research.references import reference_aliases, project_references, REVIEW_REFERENCE_FIELDS
            mapping = reference_aliases(packet["packet"])
            if mapping:
                opinion, _ = project_references(opinion, {v:k for k,v in mapping.items()}, REVIEW_REFERENCE_FIELDS)
            return "research_" + packet["role"], opinion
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
            if kind == "method" and selection_style == "routing_recovery" and packet.get("target"):
                result = deepcopy(packet["target"])
                if packet["task"]["proposed_change"] == "Use matched independent sampling":
                    result["steps"].append("Use matched independent sampling before estimating contrasts.")
            elif kind == "method" and not corrected:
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
    interrupted = set()
    # Reproduce the former consumer-only rejection after a valid paid normal
    # delivery, then consume that exact original response with the fixed rule.
    from edara.framework.policy import loop as loop_module
    from edara.framework.domain.contracts import FrameworkError
    real_validation = loop_module.require_valid
    if selection_style == "compact":
        def old_delivery_validator(decision, *args, **kwargs):
            real_validation(decision, *args, **kwargs)
            if decision.action == "conclude" and decision.parameters.get("status") == "proposal_reviewed" and not decision.parameters.get("alternatives"):
                raise FrameworkError("invalid_policy_decision", "research conclusion needs scope and considered alternatives")
        monkeypatch.setattr(loop_module, "require_valid", old_delivery_validator)
    original_complete = PolicyLoop._complete_research_step
    if selection_style == "routing_recovery":
        def complete(instance, science, step, decision, result, observation, **kwargs):
            def pause(mark):
                interrupted.add(mark)
                execution = instance.runtime.get_execution(instance.execution_id)
                instance.runtime.control(instance.execution_id, "pause", expected_control_revision=execution["control_revision"],
                    idempotency_key="fixture-pause-"+mark, reason="Offline recovery boundary")
            if decision.action == "review_version" and "review_receipt" not in interrupted:
                pause("review_receipt")
                from edara.framework.execution.context import current_context
                context = current_context(instance.db.conn)
                instance.runtime.assert_dispatch(instance.execution_id, context["owner_token"], context["control_revision"])
            value = original_complete(instance, science, step, decision, result, observation, **kwargs)
            if decision.action == "author_artifact" and decision.artifact_kind == "method" and not decision.target_version and "draft_saved" not in interrupted:
                pause("draft_saved")
            if result.get("author_result") == "unchanged" and "unchanged" not in interrupted:
                pause("unchanged")
            return value
        monkeypatch.setattr(PolicyLoop, "_complete_research_step", complete)
    try:
        result = loop.run()
        if selection_style == "compact":
            assert result["status"] == "output_blocked", result
            protected_calls = [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")]
            protected_raw = [dict(r) for r in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")]
            from edara.framework.execution.service import RuntimeService
            runtime = RuntimeService(db.conn)
            money = runtime.budget()
            original_step = dict(db.fetchone("SELECT * FROM policy_steps ORDER BY step DESC LIMIT 1"))
            assert original_step["status"] == "decision_blocked"
            assert "considered alternatives" in original_step["error"]
            monkeypatch.setattr(loop_module, "require_valid", real_validation)
            execution = runtime.get_execution(loop.execution_id)
            runtime.control(loop.execution_id, "resume", expected_control_revision=execution["control_revision"],
                idempotency_key="normal-delivery-original-receipt")
            loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", budget_microusd=budget,
                run_id=loop.run_id, execution_id=loop.execution_id)
            result = loop.run()
            assert [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")] == protected_calls
            assert [dict(r) for r in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")] == protected_raw
            assert runtime.budget() == money
            completed_step = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (original_step["step_id"],)))
            assert completed_step["decision_job_id"] == original_step["decision_job_id"]
        if selection_style == "routing_recovery":
            assert result["status"] == "paused", result
            from edara.framework.execution.service import RuntimeService
            while result["status"] == "paused":
                runtime = RuntimeService(db.conn)
                execution = runtime.get_execution(loop.execution_id)
                runtime.control(loop.execution_id,"resume",expected_control_revision=execution["control_revision"],
                    idempotency_key="fixture-resume-"+str(execution["control_revision"]))
                loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", budget_microusd=budget,
                    run_id=loop.run_id, execution_id=loop.execution_id)
                result = loop.run()
        assert result["status"] == "proposal_reviewed", result
        assert result["validation_complete"]
        corrections = [item for item in sent if item["correction"]]
        assert [item["role"] for item in corrections] == ["policy_selection", "policy_author_idea", "policy_author_idea", "policy_author_method"] + (["policy_selection"] if selection_style == "grouped" else [])
        assert all(item["role"] not in {"research_reviewer", "research_arbiter", "policy_audit"} for item in corrections)
        assert len({item["packet"]["origin_operation_id"] for item in corrections}) == (4 if selection_style == "grouped" else 3)
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")["n"] == (5 if selection_style == "grouped" else 4)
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
        assert all(step["status"] in {"done", "done_recovered"} for step in steps)
        assert all(step["audit_job_id"] is None for step in steps)
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_reviewer'")["n"] == (7 if selection_style == "routing_recovery" else 6)
        reviews = [step for step in steps if step["action"] == "review_version"]
        assert reviews and all(step["decision_job_id"] is None for step in reviews)
        assert all(db.fetchone("SELECT 1 FROM policy_science_commands WHERE idempotency_key=?", ("author-review-route:"+step["step_id"],)) for step in reviews)
        if selection_style == "routing_recovery":
            assert interrupted == {"unchanged", "draft_saved", "review_receipt"}
            noops = [step for step in steps if json.loads(step["result_json"]).get("author_result") == "unchanged"]
            assert len(noops) == 1
            assert json.loads(noops[0]["result_json"])["outcome"]["material_changes"]["changed_paths"] == []
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_arbiter'")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_audit'")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='idea'")["n"] == 2
        selection = next(json.loads(step["decision_json"]) for step in steps if step["action"] == "select_candidate")
        comparison = selection["parameters"]["comparison"]
        assert len(comparison) == 1 and comparison[0]["criteria"] == []
        if selection_style in {"compact", "routing_recovery"}:
            assert selection["parameters"]["comparison_scope"] == "single_eligible_candidate"
            assert selection["parameters"]["limitations"] == "The reviewed idea is still prospective."
        else:
            assert comparison[0]["uncertainty"] == ["The paired contrast needs method-level operationalization."]
            assert comparison[0]["notes"] == "This note belongs only to the selected candidate."
        originals = [json.loads(r["result_json"]) for r in db.fetchall("SELECT result_json FROM research_review_attempts WHERE role='reviewer'")]
        assert sum(r["items"].get("rq:rq-1", {}).get("verdict") == "partial" for r in originals) == 1
        current = science.snapshot()
        proposal = next(v for v in current["artifacts"] if v["kind"] == "proposal")
        assert proposal["eligibility"]["review_completed"]
        assert proposal["eligibility"]["qualification"] != "eligible"
        conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions ORDER BY rowid DESC LIMIT 1")["data_json"])
        assert conclusion["status"] == "proposal_reviewed" and not conclusion["empirically_validated"]
        assert conclusion["alternatives"] == []
        assert conclusion["handoff"] is None
        assert conclusion["design_qualification"] != "eligible"
        requirements = conclusion["run_requirements"]
        assert requirements["required"] and requirements["search_completed"] and requirements["completed"]
        assert requirements["disposition_authority"] == "policy_with_program_verification"
        assert len(requirements["searches"]) == len(search_http) == 2
        if selection_style == "grouped":
            assert len(requirements["accepted_dispositions"]) == 1
            assert requirements["accepted_dispositions"][0]["outcome"] == "deferred"
            assert len(requirements["accepted_dispositions"][0]["search_job_ids"]) == 2
            assert requirements["disposition_coverage"]["remaining_queries"] == 0
        else:
            assert len(requirements["accepted_dispositions"]) == 2
        assert not disposition_audits
        assert any(state["search_completed"] and not state["completed"] for state in policy.requirement_states)
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")["n"] == 0
        for quote in db.fetchall("SELECT e.quote,s.text FROM evidence e JOIN sections s ON s.section_id=e.section_id WHERE e.status='admitted'"):
            assert quote["quote"] in quote["text"]
    finally:
        loop.db.close()
        db.close()
