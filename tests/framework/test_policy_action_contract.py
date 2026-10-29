"""One pure structural registry feeds prompts and the actual dispatch boundary."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.action_contract import (
    ACTION_CONTRACT, INPUT_CONTRACT, LEGACY_INPUT_CONTRACT, SPECS, ReferenceField,
    audit_reference_rules, decision_diagnostics, task_schema,
)
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.audit import COMPILER, V4_COMPILER, build_audit_packet, compile_audit, _catalog
from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view, legal_action_projection
from edara.framework.policy.validator import require_valid
from tests.framework.test_offer_input_contract import _author_task, _selection
from tests.framework.test_policy_audit_semantics import author, observed
from tests.framework.test_policy_offers import view
from tests.framework.test_research_versions import research, idea_request


def selected_author(research):
    observation = view(research)
    offer = next(item for item in offers_from_view(observation) if item.action == "author_artifact"
                 and item.artifact_kind == "idea" and not item.target_version)
    return observation, offer, _author_task(offer)


@pytest.mark.parametrize("field,wrong_kind", [("problem_refs", "evidence"), ("evidence_refs", "rq")])
def test_new_offer_schema_and_compiler_reject_same_mistyped_reference_with_diagnostics(research, field, wrong_kind):
    observation, offer, task = selected_author(research)
    assert offer.input_contract_version == INPUT_CONTRACT
    assert Draft202012Validator(offer.task_schema).is_valid(task)
    task[field] = [next(alias for alias, item in offer.catalog.items() if item["kind"] == wrong_kind)]
    assert not Draft202012Validator(offer.task_schema).is_valid(task)
    with pytest.raises(FrameworkError) as failed:
        compile_selection(offer, _selection(offer, task))
    detail = failed.value.diagnostics["failures"][0]
    assert detail["field_path"] == "research_task." + field + ".0"
    assert detail["actual_ref_kind"] == wrong_kind and detail["correctable"] is True
    assert detail["allowed_changes"] == ["reference_alias_within_frozen_packet"]


def test_model_cannot_write_machine_action_contract_or_budget(research):
    _, offer, task = selected_author(research)
    for name, value in (("action_contract_version", ACTION_CONTRACT), ("budget_microusd", 1000000)):
        with pytest.raises(FrameworkError) as failed:
            compile_selection(offer, _selection(offer, {**task, name: value}))
        detail = failed.value.diagnostics["failures"][0]
        assert detail["field_path"] == "research_task." + name
        assert detail["correctable"] is False and not detail["allowed_changes"]


def test_validator_and_action_precheck_consume_the_same_reference_contract(research):
    db, _, _ = research
    observation, offer, task = selected_author(research)
    decision = compile_selection(offer, _selection(offer, task))
    assert decision.action_contract_version == ACTION_CONTRACT
    assert decision_diagnostics(decision, observation) == []
    changed = decision.model_copy(update={"evidence_refs": (observation["problems"][0]["problem_id"],)})
    expected = decision_diagnostics(changed, observation)
    with pytest.raises(FrameworkError) as at_validator:
        require_valid(changed, observation, allow_new_version=True, remaining_microusd=100000)
    actions = ResearchActions(SimpleNamespace(), db)
    before = db.conn.total_changes
    with pytest.raises(FrameworkError) as at_dispatch:
        actions._check(changed.model_dump(mode="json"))
    assert at_validator.value.diagnostics["failures"] == at_dispatch.value.diagnostics["failures"] == expected
    assert db.conn.total_changes == before and not db.fetchone("SELECT 1 FROM calls")


def test_compiled_head_mismatch_is_not_a_paid_reference_repair(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    observation = view(research)
    offer = next(item for item in offers_from_view(observation) if item.action == "review_version" and item.target_version == version["version_id"])
    decision = compile_selection(offer, OfferSelection(offer_id=offer.offer_id, reason="Review the exact draft.", research_task={"purpose": "Check the original prospective contrast."}))
    changed = decision.model_copy(update={"expected_head": "invented"})
    with pytest.raises(FrameworkError) as failed:
        ResearchActions(SimpleNamespace(), db)._check(changed.model_dump(mode="json"))
    detail = next(item for item in failed.value.diagnostics["failures"] if item["code"] == "action_head_mismatch")
    assert detail["field_path"] == "expected_head" and detail["correctable"] is False


def test_schema_registry_disagreement_fails_before_model_dispatch(monkeypatch):
    broken = replace(SPECS["inspect"], references=(ReferenceField("missing", ("evidence",), ("properties", "missing")),))
    monkeypatch.setitem(SPECS, "inspect", broken)
    with pytest.raises(FrameworkError) as failed:
        task_schema("inspect", "read", None, None, {}, input_contract=INPUT_CONTRACT)
    assert failed.value.code == "contract_definition_invalid"
    assert failed.value.diagnostics["next_action"] == "fix_registry_schema_before_model_call"
    assert failed.value.diagnostics["failures"][0]["correctable"] is False


@pytest.mark.parametrize('problems', [True, False])
def test_organize_task_schema_and_consumer_share_problem_references(research, problems):
    observation = view(research)
    observation['topic_core'] = {'round_id': 'round-fixture', 'operations': [
        {'operation': 'paper_selection', 'summary': 'Select relevant sources.'}]}
    if not problems:
        observation['problems'] = []
    offer = next(o for o in offers_from_view(observation) if o.action == 'organize_evidence')
    task = {'purpose': 'Organize source material.', 'problem_refs': []}
    if problems:
        task['problem_refs'] = [next(k for k, v in offer.catalog.items() if v['kind'] == 'problem')]
    assert Draft202012Validator(offer.task_schema).is_valid(task)
    compile_selection(offer, _selection(offer, task))
    task['problem_refs'] = ['unbound-storage-id']
    assert not Draft202012Validator(offer.task_schema).is_valid(task)
    with pytest.raises(FrameworkError) as failed:
        compile_selection(offer, _selection(offer, task))
    detail = failed.value.diagnostics['failures'][0]
    assert detail['field_path'] == 'research_task.problem_refs.0'
    assert detail['correctable'] is True


def test_new_audit_uses_shared_output_targets_and_rejects_source_as_evidence():
    observation = observed()
    observation["literature_hits"] = [{"hit_id": "source-A", "title": "Unadmitted source metadata"}]
    decision = author().model_copy(update={"action": "admit_evidence", "artifact_kind": None,
        "target": "source-A", "target_version": None, "expected_head": None,
        "action_contract_version": ACTION_CONTRACT})
    packet = build_audit_packet(decision, observation)
    assert packet["protocol"] == COMPILER and packet["action_contract_version"] == ACTION_CONTRACT
    assert packet["reference_rules"] == audit_reference_rules(decision.model_dump(mode="json"), observation, _catalog(observation))
    raw = {"verdict": "approve", "reason": "Read this source before assessing its relevance.",
           "prerequisites": [{"condition": "admitted_evidence", "reference": "r1"}]}
    assert not Draft202012Validator(packet["output_schema"]).is_valid(raw)
    with pytest.raises(FrameworkError) as failed:
        compile_audit(raw, decision, observation)
    detail = failed.value.diagnostics["failures"][0]
    assert detail["field_path"] == "prerequisites.0.reference" and detail["actual_ref_kind"] == "source"
    assert raw["prerequisites"][0]["reference"] == "r1" and raw["verdict"] == "approve"
    raw["prerequisites"] = []
    raw["carried_limits"] = [{"text": "Retain this limitation.", "target_ref": "r1", "deadline": "before_method"}]
    with pytest.raises(FrameworkError) as failed:
        compile_audit(raw, decision, observation)
    assert failed.value.diagnostics["failures"][0]["field_path"] == "carried_limits.0.target_ref"


def test_old_offer_input_and_audit_v4_remain_explicitly_replayable(research):
    observation = view(research)
    observation["offer_contract_version"] = LEGACY_INPUT_CONTRACT
    old = next(item for item in offers_from_view(observation) if item.action == "author_artifact" and item.artifact_kind == "idea" and not item.target_version)
    selection = _selection(old, _author_task(old))
    before = old.model_dump(mode="json")
    decision = compile_selection(before, selection)
    assert "action_contract_version" not in decision.model_dump(mode="json")
    assert compile_selection(before, selection) == decision
    packet = build_audit_packet(author(), observed(), protocol=V4_COMPILER)
    assert "action_contract_version" not in packet
    audit = compile_audit({"verdict": "reject", "reason": "The stated contrast is not yet sufficiently grounded."}, author(), observed(), protocol=V4_COMPILER)
    assert audit.verdict == "reject" and audit.compilation["version"] == V4_COMPILER


def test_new_audit_constraints_use_sourced_stage_projection_without_reinterpreting_v4():
    from edara.framework.topic.models import CONSTRAINT_POLICY
    observation = observed()
    payload = observation["research"]["topic_contract"]["payload"]
    payload.update(constraint_policy_version=CONSTRAINT_POLICY, user_constraints=["Historical flat display"],
        constraint_records=[
            {"text": "Preserve the declared design limit.", "kind": "requirement", "origin": "user",
             "strength": "required", "applies_to": ["idea"], "source_ref": "user:one"},
            {"text": "Prefer one source category.", "kind": "exclusion", "origin": "planner",
             "strength": "advisory", "applies_to": ["source_selection"], "source_ref": "planner:one"}])
    new = build_audit_packet(author(), observation)["research_goal"]
    assert new["user_constraints"] == ["Preserve the declared design limit."] and new["exclusion"] == []
    assert new["constraint_records"][0]["source_ref"] == "user:one"
    old = build_audit_packet(author(), observation, protocol=V4_COMPILER)["research_goal"]
    assert old["user_constraints"] == ["Historical flat display"] and "constraint_records" not in old


def test_legal_action_projection_still_comes_from_same_offers_without_writes(research):
    db, _, _ = research
    observation = view(research)
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        offers = offers_from_view(observation)
        projected = legal_action_projection(observation)
        for item in projected:
            assert item["enabled"] == any(offer.enabled for offer in offers if offer.action == item["action"])
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
