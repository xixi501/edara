"""Offer selection through actual bootstrap, discovery, P1a, R1 and SQLite.

Only external responses are fixed. No gap, accepted review, promotion or final
artifact is preinserted; these tests establish engineering behavior, not truth.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer
from edara.framework.research.service import ResearchService
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, PacketAuthor, TracingDispatcher, comparison_for, decision_for, run_policy,
)
from edara.framework.execution.service import RuntimeService


TOPIC = "Resource allocation under infrequent demand"
SOURCE = """# A controlled allocation fixture

## Abstract

The allocation method reserves capacity for infrequent demand. This synthetic
observation motivates a comparison of reserve policies without establishing a
general advantage for any policy.

## Method

The method compares reserve allocation with fixed allocation on matched cases.
Both conditions receive the same declared resource budget and observation units.

## Results

The fixture reports a bounded difference in missed demand between conditions.
This synthetic statement does not establish performance outside these cases.

## Limitations

The fixture provides no population estimate and no causal claim about untested
allocations. Its role is to exercise traceable evidence processing.
"""


class BootstrapResponse(FakeStageClient):
    def response(self, request):
        if "user_topic" in request:
            return {"verdict": "approve", "coverage": "The proposed scope preserves the supplied question.",
                    "issues": [], "required_changes": [], "reason": "Bounded neutral offline startup fixture."}
        return {"topic": request["topic"], "scope": "Compare prospective allocation decisions under declared demand.",
                "research_questions": ["How does reserve allocation change missed infrequent demand?",
                                       "Which allocation assumptions limit this comparison?"],
                "scope_question_indices": [1, 2],
                "required_question_indices_by_stage": {"idea": [1], "method": [1, 2], "proposal": [1, 2]},
                "query_directions": [{"name": "allocation contrast", "queries": ["reserve allocation missed demand"]},
                                     {"name": "boundary assumptions", "queries": ["allocation comparison assumptions"]}],
                "inclusion": ["Use explicit resource allocation scenarios."],
                "exclusion": ["No casino or real-money gambling simulation."],
                "min_papers": 1, "max_papers": 3}


class SearchResponse:
    def __init__(self):
        self.requests = []

    def search(self, query, *, max_results=None, exclude_title=None):
        self.requests.append(query)
        return [WorkItem(source="fixture", external_id="allocation-observation", title=TOPIC,
                         authors="Offline fixture", year="2026", url="https://example.org/allocation-fixture",
                         abstract="Resource allocation and infrequent demand motivate a bounded prospective contrast.")]


class EvidenceResponse(FakeStageClient):
    def response(self, packet):
        assert packet["evidence"] and packet["problems"]
        return {"assessments": [{"problem_ref": problem["problem_ref"], "verdict": "supports",
                    "evidence_refs": [packet["evidence"][0]["evidence_ref"]],
                    "reason": "The cited observation motivates this prospective question; it does not establish its answer.",
                    "limitations": ["Only a fixed source fixture was assessed."]} for problem in packet["problems"]]}


class ContrastAuthor(PacketAuthor):
    def response(self, packet):
        result = super().response(packet)
        if packet["materials"]:
            change = packet["task"]["proposed_change"]
            result["title"] = "A paired allocation contrast" if "paired" in change else "A reserve capacity contrast"
            result["mechanism"] = ("Pair observation units before comparing the same resource budgets."
                                   if "paired" in change else "Vary reserved capacity while keeping total resources fixed.")
            result["prediction"] = ("The paired comparison predicts a different missed-demand contrast."
                                    if "paired" in change else "More reserve capacity predicts a bounded reduction in missed demand.")
        return result


class ContrastReviewer(FakeStageClient):
    def __init__(self, db, *, partial_reserve=False):
        super().__init__(db)
        self.partial_reserve = partial_reserve

    def response(self, request):
        result = super().response(request)
        target = request["packet"]["target"]
        if (self.partial_reserve and target["kind"] == "idea"
                and "Vary reserved capacity" in target["payload"]["mechanism"]):
            result["items"]["rq:rq-1"] = {"verdict": "partial", "reason": "The unit pairing needed by the question is unspecified.",
                "evidence_ids": [], "required_changes": ["State how observation units are paired before comparing allocations."]}
        return result


def reviewers(db, *, partial_reserve=False):
    return [Reviewer(f"offer-fixture-reviewer-{index}", "fixture",
                hashlib.sha256(f"offer-reviewer-{index}".encode()).hexdigest(),
                ContrastReviewer(db, partial_reserve=partial_reserve)) for index in range(3)]


def prepare(tmp_path, *, with_source=True, require_supplementary_search=None):
    source = tmp_path / "source.md" if with_source else None
    if source:
        source.write_text(SOURCE, encoding="utf-8")
    result = bootstrap(tmp_path / "topics", TOPIC, files=[source] if source else [], mode="fake", budget_microusd=2_000_000,
        require_supplementary_search=require_supplementary_search, evidence_search_policy=None,
        min_papers=1, max_papers=3, planner_factory=lambda db, budget: BootstrapResponse(db),
        audit_factory=lambda db, budget: BootstrapResponse(db))
    db = Database(Path(result["workspace"]) / "research.db")
    scientific = ResearchService(db.conn)
    assert not scientific.snapshot()["artifacts"]
    assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM p2_gaps")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind IN ('topic_plan','startup_audit')")["n"] == 2
    return db, scientific, {**result, "fixture_source": str(source) if source else None}


def choose_work(observation, *, repair_partial=False, source_kind="uploads"):
    problems = [item for item in observation["problems"] if item.get("family_id") == "topic"]
    evidence = [item["evidence_id"] for item in observation["evidence"]]
    common = {"problem_ids": [item["problem_id"] for item in problems], "evidence_refs": evidence}
    if not observation["literature_hits"] and not evidence:
        return decision_for(observation, "seek_evidence", **common,
            proposed_change="Read reference metadata for the declared allocation contrast and its assumptions.",
            parameters={"queries": ["reserve allocation missed demand", "allocation comparison assumptions"], "max_results": 2})
    if not evidence:
        if source_kind == "reference":
            hit = observation["literature_hits"][0]
            return decision_for(observation, "admit_evidence", target=hit["hit_id"], **common,
                reason="Read the source corresponding to the exact discovered reference, without treating metadata as evidence.")
        document = next(item for item in observation["staged_documents"] if not item.get("processed"))
        return decision_for(observation, "admit_evidence", **common,
            parameters={"source": "uploads", "document_sha256": document["document_sha256"]},
            reason="Read the exact staged source bytes as evidence for the bounded question.")
    if not any(item["applicable"] for item in observation["evidence_assessments"]):
        return decision_for(observation, "assess_evidence", **common,
            proposed_change="Separate what the admitted observations support from the untested allocation prediction.")
    candidates = observation["candidates"]
    if len(candidates) < 2:
        kind = "paired observation units" if candidates else "reserve capacity"
        required = observation["research"]["topic_contract"]["payload"]["required_rq_ids_by_stage"]["idea"]
        return decision_for(observation, "author_artifact", artifact_kind="idea", **common,
            proposed_change="Form a prospective contrast using " + kind + ".",
            parameters={"motivation": {"claim": "The admitted observations motivate a prospective " + kind + " comparison.",
                "reason": "The source provides a bounded observation and leaves its generalization unresolved.", "rq_ids": required}})
    for candidate in candidates:
        if candidate["eligibility"].get("review_bundle_id") is None:
            return decision_for(observation, "review_version", target=candidate)
        if repair_partial and candidate["eligibility"]["qualification"] == "ineligible":
            family = next(item["family_id"] for item in observation["families"] if candidate["version_id"] in item["version_ids"])
            problem = next(item for item in observation["problems"]
                           if item.get("family_id") == family and item.get("criterion") == "rq:rq-1")
            return decision_for(observation, "author_artifact", target=candidate, artifact_kind="idea", family_id=family,
                problem_ids=[problem["problem_id"]], proposed_change="Specify paired observation units before comparing fixed resource budgets.")
    if observation["research"]["current_selection"] is None:
        eligible = [item for item in candidates if item["eligibility"]["qualification"] == "eligible"]
        chosen = next(item for item in eligible if "Pair observation units" in item["payload"]["mechanism"])
        return decision_for(observation, "select_candidate", target=chosen,
                            parameters={"comparison": comparison_for(candidates)})
    selected_id = observation["research"]["current_selection"]["version_id"]
    parent = next(item for item in candidates if item["version_id"] == selected_id)
    for kind in ("method", "proposal"):
        artifact = next((item for item in observation["research"]["artifacts"] if item["kind"] == kind), None)
        if artifact is None:
            return decision_for(observation, "author_artifact", artifact_kind=kind,
                parent_versions=[parent["version_id"]], **common,
                proposed_change="Make the qualified prospective allocation design explicit at the next stage.")
        if artifact["eligibility"].get("review_bundle_id") is None:
            return decision_for(observation, "review_version", target=artifact)
        parent = artifact
    return decision_for(observation, "conclude", target=parent, evidence_refs=evidence, parameters={
        "status": observation.get("completion_target", "design_ready"),
        "scope": "Prospective design only; no empirical effect has been established.",
        "alternatives": ["Retain an unresolved design when the independent stage criteria are not met."],
        "limitations": ["External responses are fixed offline fixtures."], "unresolved": [],
        "reopen_conditions": ["New evidence or a changed design requires independent review."],
        "r5_todos": ["Design and independently qualify an ExperimentPlan before execution."]})


@pytest.mark.parametrize("source_kind,repair_partial", [("uploads", False), ("reference", False), ("uploads", True)])
def test_empty_topic_to_reviewed_proposal_uses_selected_offers_and_actual_scientific_services(tmp_path, source_kind, repair_partial, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("The end-to-end fixture must never contact an external HTTP endpoint")
    monkeypatch.setattr("httpx.Client.request", no_network)
    monkeypatch.setattr("httpx.AsyncClient.request", no_network)
    db, scientific, boot = prepare(tmp_path)
    try:
        search, author, assessor = SearchResponse(), ContrastAuthor(db), EvidenceResponse(db)
        suite = reviewers(db, partial_reserve=repair_partial)
        policy = ObservingPolicy(lambda view: choose_work(view, repair_partial=repair_partial, source_kind=source_kind))
        result, dispatcher = run_policy(db, policy, steps=None, scout_search=search,
            p2_clients={"idea": author, "method": author}, p3_editor=author,
            evidence_assessor=assessor, reviewers=suite,
            supplement_document=Path(boot["fixture_source"]) if source_kind == "reference" else None)
        assert result["status"] == "proposal_reviewed", result
        actions = [item["action"] for item in dispatcher.dispatched]
        assert actions[:3] == ["seek_evidence", "admit_evidence", "assess_evidence"]
        assert actions.count("author_artifact") == (5 if repair_partial else 4)
        assert actions.count("review_version") == (5 if repair_partial else 4)
        assert actions.count("select_candidate") == 1 and actions[-1] == "conclude"
        assert len(search.requests) == 2
        state = scientific.snapshot()
        assert len(state["candidates"]) == 2
        assert {item["kind"] for item in state["artifacts"]} == {"idea", "method", "proposal"}
        assert all(item["eligibility"]["qualification"] == "eligible" for item in state["artifacts"])
        assert db.fetchone("SELECT COUNT(*) n FROM p2_gaps WHERE status<>'proposed'")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_reviewer'")["n"] == (7 if repair_partial else 6)
        assert db.fetchone("SELECT COUNT(DISTINCT reviewer_id) n FROM research_review_attempts WHERE role='reviewer'")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 1
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")["n"] == 0
        for row in db.fetchall("SELECT e.quote,s.text FROM evidence e JOIN sections s ON s.section_id=e.section_id WHERE e.status='admitted'"):
            assert row["quote"] and row["quote"] in row["text"]
        conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions ORDER BY rowid DESC LIMIT 1")["data_json"])
        assert conclusion["status"] == "proposal_reviewed" and conclusion["empirically_validated"] is False
        assert conclusion["workflow_status"] == "completed" and conclusion["design_qualification"] == "eligible"
        assert conclusion["review_summary"]["required_reviewers"] == conclusion["review_summary"]["completed_reviewers"] == 3
        assert conclusion["review_summary"]["review_completed"] is True
        assert conclusion["handoff"] is None
        view = snapshot(db.conn, budget_microusd=100_000)
        assert view["staged_documents"] and all(item["processed"] for item in view["staged_documents"])
        assert not any(item.action == "admit_evidence" and item.parameters.get("source") == "uploads"
                       and item.enabled for item in offers_from_view(view))
        steps = db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? AND status='done'", (result["run_id"],))
        model_steps = [step for step in steps if step["offer_json"]]
        program_steps = [step for step in steps if step["offer_json"] is None]
        assert model_steps and all(json.loads(step["offer_json"])["offer_id"] for step in model_steps)
        assert all(json.loads(step["decision_json"])["contract_version"] == boot["contract"]["version_id"] for step in steps)
        assert len(policy.selections) == len(model_steps)
        # Automatic Review is bound to the original author receipt; it must
        # not invent a model selection, audit, or scientific qualification.
        from edara.framework.policy.author_review import verified_route
        assert len(program_steps) == actions.count("review_version")
        assert all(step["action"] == "review_version" and step["selection_json"] is None
                   and step["decision_job_id"] is None and step["audit_job_id"] is None
                   and verified_route(db.conn, dict(step), json.loads(step["decision_json"]))
                   for step in program_steps)
        opaque_ids = {item["version_id"] for item in state["artifacts"]} | {
            item["evidence_id"] for item in view["evidence"]} | {boot["contract"]["version_id"], boot["mandate_version"]}
        for response in policy.selections:
            assert set(response) == {"offer_id", "reason", "research_task"}
            assert not any(identity in json.dumps(response["research_task"]) for identity in opaque_ids)
        assert db.fetchone("SELECT COUNT(*) n FROM calls c LEFT JOIN jobs j ON c.job_id=j.job_id WHERE j.job_id IS NULL")["n"] == 0
        if repair_partial:
            originals = db.fetchall("SELECT result_json FROM research_review_attempts WHERE role='reviewer' AND result_json LIKE '%partial%'")
            assert len(originals) == 1
            assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='idea'")["n"] == 3
    finally:
        db.close()


class SearchDispositionPolicy(ObservingPolicy):
    """The model fixture interprets actual search results using public aliases."""
    def select(self, offers, observation, **kwargs):
        selected = super().select(offers, observation, **kwargs)
        offer = next(item for item in offers if item["offer_id"] == selected.offer_id)
        if offer["action"] == "conclude":
            searches = observation["run_requirements"]["searches"]
            assert searches and all(item["hit_count"] == 0 and item["work_count"] == 0 for item in searches)
            aliases = {item["id"]: alias for alias, item in offer["catalog"].items() if item["kind"] == "search"}
            task = {**selected.research_task, "search_dispositions": [
                {"search_ref": aliases[item["job_id"]], "outcome": "no_hits", "source_refs": [],
                 "reason": "The completed bounded query returned no references; this does not establish absence of the proposed effect."}
                for item in searches]}
            selected = selected.model_copy(update={"research_task": task})
            self.selections[-1] = selected.model_dump(mode="json")
        return selected


@pytest.mark.parametrize("required", [False, True])
def test_seed_first_design_requires_actual_supplementary_search_only_when_requested(tmp_path, required):
    db, scientific, _ = prepare(tmp_path, require_supplementary_search=required)
    try:
        def choose(observation):
            assert observation["mandate"]["require_supplementary_search"] is required
            assert observation["run_requirements"]["required"] is required
            if not observation["evidence"]:
                document = observation["staged_documents"][0]
                return decision_for(observation, "admit_evidence", parameters={
                    "source": "uploads", "document_sha256": document["document_sha256"]},
                    reason="Read the supplied seed before deciding which supplementary references are needed.")
            proposal = next((a for a in observation["research"]["artifacts"] if a["kind"] == "proposal"), None)
            if required and proposal and proposal["eligibility"]["qualification"] == "eligible":
                terminal = [o for o in offers_from_view(observation) if o.action == "conclude" and o.operation in {observation.get("completion_target", "design_ready"), "inconclusive"}]
                assert terminal and all(not o.enabled for o in terminal)
                assert not observation["run_requirements"]["search_completed"]
                return decision_for(observation, "request_user_input", parameters={"status": "needs_resources",
                    "question": "Provide an explicitly configured supplementary search source before validating this run.",
                    "independent_work_remaining": False})
            return choose_work(observation)

        author = ContrastAuthor(db)
        policy = ObservingPolicy(choose)
        result, dispatcher = run_policy(db, policy, steps=None,
            p2_clients={"idea": author, "method": author}, p3_editor=author,
            evidence_assessor=EvidenceResponse(db), reviewers=reviewers(db))
        assert dispatcher.dispatched[0]["action"] == "admit_evidence"
        assert not any(d["action"] == "seek_evidence" for d in dispatcher.dispatched)
        proposal = next(a for a in scientific.snapshot()["artifacts"] if a["kind"] == "proposal")
        assert proposal["eligibility"]["qualification"] == "eligible"
        assert result["status"] == ("needs_resources" if required else "proposal_reviewed"), result
        assert result["validation_complete"] is (not required)
        assert result["run_requirements"]["completed"] is (not required)
        if required:
            assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
        else:
            conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
            assert conclusion["empirically_validated"] is False
    finally:
        db.close()


@pytest.mark.parametrize("with_disposition", [False, True])
def test_required_zero_hit_search_needs_a_bound_model_disposition_before_completion(tmp_path, with_disposition):
    db, scientific, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        class NoHits(SearchResponse):
            def search(self, query, *, max_results=None, exclude_title=None):
                self.requests.append(query)
                return []

        search = NoHits()
        def choose(observation):
            requirements = observation["run_requirements"]
            assert requirements["required"] and not requirements["completed"]
            if not requirements["search_completed"]:
                problem = next(p for p in observation["problems"] if p.get("family_id") == "topic")
                return decision_for(observation, "seek_evidence", problem_ids=[problem["problem_id"]],
                    proposed_change="Check for supplementary source references beyond the empty initial workspace.",
                    parameters={"queries": ["reserve allocation missed demand"], "max_results": 2})
            assert requirements["searches"] and all(s["hit_count"] == 0 and s["work_count"] == 0 for s in requirements["searches"])
            outcome = next(o for o in observation["outcomes"] if o["result"].get("queries") == 1)
            return decision_for(observation, "conclude", evidence_refs=[outcome["step_id"]], parameters={
                "status": "inconclusive", "scope": "Only the declared supplementary query is covered.",
                "alternatives": ["Seek a different justified source or request user material."],
                "limitations": ["No source body was obtained and no empirical result is established."],
                "reopen_conditions": ["New material or a justified new query becomes available."]})

        policy = (SearchDispositionPolicy if with_disposition else ObservingPolicy)(choose)
        result, dispatcher = run_policy(db, policy, steps=None if with_disposition else 2, scout_search=search)
        # A missing required disposition is rejected before audit or dispatch.
        assert [d["action"] for d in dispatcher.dispatched] == (
            ["seek_evidence", "conclude"] if with_disposition else ["seek_evidence"])
        assert len(search.requests) == 1 and len(policy.audited) == int(with_disposition)
        assert scientific.snapshot()["artifacts"] == []
        if with_disposition:
            assert result["status"] == "inconclusive", result
            assert result["validation_complete"] is True and result["run_requirements"]["completed"] is True
            task = policy.selections[-1]["research_task"]
            assert task["search_dispositions"][0]["search_ref"] == "s1"
            conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
            assert conclusion["empirically_validated"] is False
            assert conclusion["search_dispositions"][0]["search_job_id"] == result["run_requirements"]["searches"][0]["job_id"]
        else:
            assert result["status"] == "output_blocked", result
            assert result.get("validation_complete", False) is False
            assert not result.get("run_requirements", {}).get("completed", False)
            assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    finally:
        db.close()


def test_user_stop_with_unmet_search_requirement_remains_stopped_and_incomplete(tmp_path):
    db, scientific, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        def choose(observation):
            runtime = RuntimeService(db.conn)
            state = runtime.get_execution(loop.execution_id)
            assert not observation["run_requirements"]["completed"]
            runtime.control(loop.execution_id, "stop", expected_control_revision=state["control_revision"],
                idempotency_key="user-stops-required-search", reason="The user stops before any supplementary search.")
            return decision_for(observation, "request_user_input", parameters={"status": "needs_resources",
                "question": "Supplementary search remains incomplete.", "independent_work_remaining": False})

        policy = ObservingPolicy(choose)
        dispatcher = TracingDispatcher(db.path.parent, mode="fake")
        loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
                         budget_microusd=100_000)
        result = loop.run()
        assert result["status"] == "stopped", result
        assert result["validation_complete"] is False
        assert result["run_requirements"]["completed"] is False
        assert dispatcher.dispatched == [] and scientific.snapshot()["artifacts"] == []
        assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    finally:
        db.close()


def test_failed_supplementary_transport_can_stop_for_resources_without_completing_validation(tmp_path):
    db, scientific, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        class UnavailableSearch(SearchResponse):
            def search(self, query, *, max_results=None, exclude_title=None):
                self.requests.append(query)
                raise RuntimeError("The fixed external search fixture is unavailable")

        search = UnavailableSearch()
        def choose(observation):
            requirement = observation["run_requirements"]
            assert requirement["required"] and not requirement["completed"]
            if not observation["recent_steps"]:
                problem = next(p for p in observation["problems"] if p.get("family_id") == "topic")
                return decision_for(observation, "seek_evidence", problem_ids=[problem["problem_id"]],
                    proposed_change="Look for supplementary source material using the declared query.",
                    parameters={"queries": ["reserve allocation missed demand"], "max_results": 2})
            assert not requirement["search_completed"]
            assert not any(o.enabled and o.action == "conclude" and o.operation in {observation.get("completion_target", "design_ready"), "inconclusive"}
                           for o in offers_from_view(observation))
            return decision_for(observation, "request_user_input", parameters={"status": "needs_resources",
                "question": "Restore the supplementary search source; the previous failed request returned no verified result.",
                "independent_work_remaining": False})

        result, _ = run_policy(db, ObservingPolicy(choose), steps=None, scout_search=search)
        assert result["status"] == "needs_resources", result
        assert result["validation_complete"] is False
        assert result["run_requirements"]["search_completed"] is False
        assert len(search.requests) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
        assert scientific.snapshot()["artifacts"] == []
    finally:
        db.close()


def test_zero_hit_search_can_end_inconclusively_using_its_actual_outcome_alias(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("The empty-search fixture must not contact an external endpoint")
    monkeypatch.setattr("httpx.Client.request", no_network)
    monkeypatch.setattr("httpx.AsyncClient.request", no_network)
    db, scientific, _ = prepare(tmp_path, with_source=False)
    try:
        class NoHits(SearchResponse):
            def search(self, query, *, max_results=None, exclude_title=None):
                self.requests.append(query)
                return []

        search = NoHits()
        def choose(observation):
            outcomes = observation.get("outcomes", [])
            if not outcomes:
                problem = next(p for p in observation["problems"] if p.get("family_id") == "topic")
                return decision_for(observation, "seek_evidence", problem_ids=[problem["problem_id"]],
                    proposed_change="Determine whether the bounded search returns usable source references.",
                    parameters={"queries": ["reserve allocation missed demand"], "max_results": 2})
            outcome = next(o for o in outcomes if o["result"].get("queries") == 1)
            assert outcome["result"]["hits"] == 0
            return decision_for(observation, "conclude", evidence_refs=[outcome["step_id"]], parameters={
                "status": "inconclusive", "scope": "Only the completed bounded search is covered; absence of hits does not establish absence of an effect.",
                "limitations": ["No source body was obtained or admitted."],
                "unresolved": ["The prospective allocation contrast lacks supporting source material."],
                "alternatives": ["Request user-provided sources or a separately justified search direction."],
                "reopen_conditions": ["New source material or an explicit changed search strategy."]})

        policy = ObservingPolicy(choose)
        result, dispatcher = run_policy(db, policy, steps=None, scout_search=search)
        assert result["status"] == "inconclusive", result
        assert [d["action"] for d in dispatcher.dispatched] == ["seek_evidence", "conclude"]
        assert len(search.requests) == 1 and len(policy.audited) == 1
        assert policy.audited[0][0]["action"] == "conclude"
        assert policy.selections[-1]["research_task"]["evidence_refs"] == ["o1"]
        search_step = db.fetchone("SELECT step_id FROM policy_steps WHERE policy_run_id=? AND action='seek_evidence'", (result["run_id"],))["step_id"]
        conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
        assert conclusion["evidence_refs"] == [search_step]
        assert conclusion["reference_bindings"][0]["reference"] == search_step
        assert conclusion["empirically_validated"] is False and conclusion["handoff"] is None
        assert scientific.snapshot()["artifacts"] == []
        for table in ("evidence", "p2_gaps", "research_review_bundles", "research_promotions"):
            assert db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"] == 0
    finally:
        db.close()
