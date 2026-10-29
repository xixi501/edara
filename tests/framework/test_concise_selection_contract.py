"""Narrative comparison details do not change selection authority."""
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.action_contract import (
    INPUT_CONTRACT, V2_INPUT_CONTRACT, ACTION_CONTRACT, task_schema,
    is_explanatory_selection_path, is_explanatory_selection_value,
)
from edara.framework.policy.offers import OfferSelection, offers_from_view, compile_selection
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
from tests.framework.test_research_versions import research, idea_request, approve


def selected(research, *, second=False, old=False):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(), idempotency_key="concise-policy",
                                execution_context={"source": "test", "actor": "fixture"})
    first = service.create_version(idea_request(contract))
    approve(db, service, first)
    if second:
        other = service.create_version(idea_request(contract, artifact="idea-b", key="other-idea",
            payload={**first["payload"], "title": "A distinct allocation contrast"}))
        approve(db, service, other)
    observation = view(research)
    if old:
        observation["offer_contract_version"] = V2_INPUT_CONTRACT
    offer = next(o for o in offers_from_view(observation)
                 if o.action == "select_candidate" and o.target_version == first["version_id"])
    return first, observation, offer


def choice(offer, task):
    return OfferSelection(offer_id=offer.offer_id, reason="Invest in this reviewed prospective contrast while retaining its limits.",
                          research_task=task)


def test_single_eligible_selection_reaches_real_consumer_without_invented_criteria(research):
    db, service, _ = research
    version, _, offer = selected(research)
    assert Draft202012Validator(offer.task_schema).is_valid({"limitations": "No empirical outcome is known."})
    decision = compile_selection(offer, choice(offer, {"limitations": "No empirical outcome is known."}))
    comparison = decision.parameters["comparison"]
    assert comparison == [{"version_id": version["version_id"], "reason": decision.reason, "criteria": []}]
    assert decision.parameters["comparison_scope"] == "single_eligible_candidate"
    assert decision.input_contract_version == INPUT_CONTRACT
    assert decision.parameters["limitations"] == "No empirical outcome is known."
    before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    policy = ObservingPolicy(lambda current: decision_for(current, "select_candidate",
        target=next(a for a in current["research"]["artifacts"] if a["version_id"] == version["version_id"]),
        reason=decision.reason))
    _, dispatcher = run_policy(db, policy, steps=1)
    assert service.current_selection()["version_id"] == version["version_id"]
    assert dispatcher.dispatched[0]["parameters"]["comparison"][0]["criteria"] == []
    assert not policy.audited
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before


def test_candidate_scoped_notes_remain_scoped_and_evidence_stays_typed(research):
    version, _, offer = selected(research)
    candidate = next(k for k, v in offer.catalog.items() if v["id"] == version["version_id"])
    evidence = next(k for k, v in offer.catalog.items() if v["kind"] == "evidence")
    task = {"uncertainty": ["A global limitation."], "comparison": [{"candidate_ref": candidate,
        "uncertainty": ["This candidate needs a precise contrast."], "notes": "Keep this local statement.",
        "criteria": [{"criterion": "source boundary", "assessment": "Admitted evidence is limited.",
                      "evidence_refs": [evidence], "limitations": "The supporting source is bounded."}]}]}
    original = deepcopy(task)
    decision = compile_selection(offer, choice(offer, task))
    saved = decision.parameters["comparison"][0]
    assert saved["uncertainty"] == task["comparison"][0]["uncertainty"]
    assert saved["notes"] == task["comparison"][0]["notes"]
    assert saved["criteria"][0]["limitations"] == task["comparison"][0]["criteria"][0]["limitations"]
    assert decision.parameters["uncertainty"] == ["A global limitation."]
    assert task == original
    assert saved["criteria"][0]["evidence_refs"] == [offer.catalog[evidence]["id"]]


def test_multiple_eligible_candidates_cannot_use_implicit_single_candidate_choice(research):
    _, _, offer = selected(research, second=True)
    with pytest.raises(FrameworkError, match="Multiple eligible"):
        compile_selection(offer, choice(offer, {}))
    candidates = [key for key, value in offer.catalog.items() if value.get("artifact_kind") == "idea"]
    task = {"comparison": [{"candidate_ref": key, "reason": "Explicitly compare this actual candidate."}
                           for key in candidates]}
    decision = compile_selection(offer, choice(offer, task))
    assert len(decision.parameters["comparison"]) == 2
    assert all(not c["criteria"] for c in decision.parameters["comparison"])
    task["comparison"][1].pop("reason")
    with pytest.raises(FrameworkError, match="own reason"):
        compile_selection(offer, choice(offer, task))


def test_historical_v2_schema_and_compilation_remain_strict(research):
    version, _, offer = selected(research, old=True)
    candidate = next(k for k, v in offer.catalog.items() if v["id"] == version["version_id"])
    task = {"comparison": [{"candidate_ref": candidate, "reason": "Compare this actual candidate.",
                            "criteria": [{"criterion": "readiness", "assessment": "The current version is eligible."}]}]}
    assert offer.task_schema["title"] == "SelectionTask"
    assert "uncertainty" not in offer.task_schema["$defs"]["Comparison"]["properties"]
    decision = compile_selection(offer, choice(offer, task))
    assert decision.action_contract_version == ACTION_CONTRACT
    assert "input_contract_version" not in decision.model_dump(mode="json")
    with pytest.raises(FrameworkError):
        compile_selection(offer, choice(offer, {}))
    task["comparison"][0]["uncertainty"] = ["A preserved but historically undeclared local note."]
    assert not Draft202012Validator(offer.task_schema).is_valid(task)


@pytest.mark.parametrize("field", ["budget_microusd", "input_contract_version", "candidate_ref"])
def test_explanatory_fields_cannot_override_machine_fields(research, field):
    _, _, offer = selected(research)
    with pytest.raises(FrameworkError):
        compile_selection(offer, choice(offer, {field: "unexpected binding"}))


@pytest.mark.parametrize("path,allowed", [
    ("research_task.comparison.0.uncertainty", True),
    (("research_task", "comparison", 1, "criteria", 0, "limitations"), True),
    ("/research_task/method_note", True),
    ("research_task.comparison.0.budget_note", False),
    ("research_task.comparison.0.budget_limit_note", False),
    ("research_task.comparison.0.evidence_refs_note", False),
    ("research_task.requirements", False),
    ("items.grounding.verdict", False),
])
def test_explanation_classifier_is_narrow_and_non_operational(path, allowed):
    assert is_explanatory_selection_path(path) is allowed
    assert is_explanatory_selection_value(["Keep the complete note."])
    for value in (True, 3, {"verdict": "approve"}, ["text", 5]):
        assert not is_explanatory_selection_value(value)
