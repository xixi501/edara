"""Normal delivery does not require an invented alternative research route."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.science_models import conclusion_field_errors
from edara.framework.policy.offers import PolicyOffer, offer_to_decision
from edara.framework.policy.action_contract import INPUT_CONTRACT, task_schema
from edara.framework.policy.conclusions import proposed_report
from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.validator import validate, requires_audit
from edara.framework.research.policy import LIGHT_POLICY


@pytest.mark.parametrize("status,needs_alternatives", [
    ("proposal_reviewed",False),("design_ready",False),
    ("inconclusive",True),("direction_abandoned",True),
    ("technical_blocked",False),("needs_resources",False),("needs_user_decision",False),("user_stopped",False),
])
def test_shared_status_rule_does_not_require_alternatives_for_delivery_or_runtime_facts(status,needs_alternatives):
    errors=conclusion_field_errors(status,"Bounded report",[])
    assert bool(errors) is needs_alternatives
    assert not conclusion_field_errors(status,"Bounded report",["An actual considered option"])


@pytest.mark.parametrize("status",["proposal_reviewed","design_ready"])
def test_frozen_optional_field_compiles_and_validates_without_inventing_science(status):
    catalog={"v1":{"kind":"version","id":"proposal-current","label":"Current proposal"}}
    offer=PolicyOffer(offer_id="offer-deliver",action="conclude",operation=status,target_version="proposal-current",
        expected_head="proposal-current",catalog=catalog,review_policy_version=LIGHT_POLICY,
        contract_version="contract",mandate_version="mandate",observation_id="observation",input_contract_version=INPUT_CONTRACT,
        task_schema=task_schema("conclude",status,None,"proposal-current",catalog,input_contract=INPUT_CONTRACT))
    selection={"offer_id":offer.offer_id,"reason":"Deliver the saved design and independent findings.",
        "research_task":{"scope":"The declared design only", "limitations":["No experiment was performed."],"unresolved":["Resource details remain open."]}}
    original=deepcopy(selection)
    assert "alternatives" not in offer.task_schema["required"]
    decision=offer_to_decision(offer,selection)
    view={"schema_version":"policy-research/v1","observation_id":"observation","review_policy_version":LIGHT_POLICY,
        "legal_actions":[{"action":"conclude"}],"mandate":{"version_id":"mandate"},
        "research":{"topic_contract":{"version_id":"contract"},"selection_revision":0,"artifacts":[{
            "version_id":"proposal-current","kind":"proposal","eligibility":{"qualification":"eligible","review_completed":True}}]}}
    assert validate(decision,view,allow_new_version=True,remaining_microusd=0)==[]
    report=proposed_report(decision)
    assert report["alternatives"]==[] and report["limitations"]==selection["research_task"]["limitations"]
    assert report["unresolved"]==selection["research_task"]["unresolved"]
    assert selection==original
    assert not requires_audit(decision)
    # Keeping the original fields optional never waives phase or search conditions.
    missing=deepcopy(view);missing["research"]["artifacts"][0]["eligibility"].update(review_completed=False,qualification="undetermined")
    assert validate(decision,missing,allow_new_version=True,remaining_microusd=0)
    unsearched=deepcopy(view);unsearched["run_requirements"]={"required":True,"search_completed":False}
    assert any("supplementary_search_required" in e for e in validate(decision,unsearched,allow_new_version=True,remaining_microusd=0))


@pytest.mark.parametrize("status",["inconclusive","direction_abandoned"])
def test_early_scientific_stop_still_requires_alternatives_at_compilation(status):
    offer=PolicyOffer(offer_id="offer-early",action="conclude",operation=status,input_contract_version=INPUT_CONTRACT)
    with pytest.raises(FrameworkError,match="considered alternatives"):
        offer_to_decision(offer,{"offer_id":offer.offer_id,"reason":"Consider stopping the research route.","research_task":{"scope":"Bounded search"}})
    decision=PolicyDecision(action="conclude",reason="Consider early stopping",review_policy_version=LIGHT_POLICY,parameters={"status":status})
    assert requires_audit(decision) is (status=="inconclusive")


@pytest.mark.parametrize("status",["proposal_reviewed","design_ready","inconclusive","direction_abandoned"])
def test_scientific_scope_cannot_be_empty(status):
    assert "explicit scope" in conclusion_field_errors(status,{},["Considered option"])[0]
