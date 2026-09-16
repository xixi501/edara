from __future__ import annotations

import pytest
from edara.agent.execution_state import prepare_skill, prepare_skill_execution_batch
from edara.agent.plan_state import prepare_plan_updates
from edara.agent.research_kernel import ResearchEvidenceAgentKernel
from edara.agent.research_evidence_skills import SEARCH_CAPABILITY
from edara.agent.skill import FakeSkillAdapter
from edara.agent.skill_contracts import build_skill_invocation, build_skill_spec
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateStoreError
from edara.agent.task_state import initialize_task, read_task_root
from edara.agent.turn_state import (
    TURN_CODECS,
    pending_turn,
    policy_materials_match,
    prepare_turn_batch,
    validate_turn_transition,
)
from test_agent_task_state import CODECS, VALIDATORS, payload, plan_updates, NOW

TURN_TEST_CODECS = (*CODECS, *TURN_CODECS)


TURN_TEST_VALIDATORS = VALIDATORS | {"turn": validate_turn_transition}


def test_automatic_decision_preparation_and_result_resume_as_one_turn(tmp_path):
    skill = FakeSkillAdapter()
    fields = {key: value for key, value in skill.skill_spec.items() if key not in {"schema_version", "skill_spec_id"}}
    fields["capability_id"] = SEARCH_CAPABILITY
    skill._skill_spec = build_skill_spec(**fields)
    with AgentStateStoreV2.create(tmp_path, codecs=TURN_TEST_CODECS, validators=TURN_TEST_VALIDATORS,
            source_manifest={"fixture": "selection lifecycle, fake digest Skill only"}) as store:
        task = payload(store)
        task["allowed_capabilities"] = sorted(["agent.plan.extend", SEARCH_CAPABILITY])
        initialize_task(store, task)
        root = read_task_root(store.view())
        store.commit(store.head(), CommitBatch(plan_updates(store, root, capability=SEARCH_CAPABILITY)))
        from edara.agent.plan_state import read_plan
        plan = read_plan(store.view())
        prepared = ResearchEvidenceAgentKernel().prepare_turn(plan=plan)
        source = store.head()
        arguments = dict(source_state_ref=source, created_at=NOW, auto_rule_id=prepared.auto_rule_id)
        forged = dict(prepared.auto_action) | {"plan_node_id": "unselected-node"}
        with pytest.raises(StateStoreError, match="Kernel's legal action"):
            store.commit(source, prepare_turn_batch(store, selected_action=forged, **arguments))
        store.commit(source, prepare_turn_batch(store, selected_action=prepared.auto_action, **arguments))
        turn = pending_turn(store.view())
        assert turn["selected_action"] == prepared.auto_action
    with AgentStateStoreV2.open(tmp_path, codecs=TURN_TEST_CODECS, validators=TURN_TEST_VALIDATORS, writable=True) as store:
        assert pending_turn(store.view()) == turn
        with pytest.raises(StateStoreError, match="pending turn"):
            store.commit(store.head(), prepare_turn_batch(store, source_state_ref=store.head(), created_at=NOW,
                selected_action=prepared.auto_action, auto_rule_id=prepared.auto_rule_id))
        call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id="node-0", inputs={"subject_sha256": "a" * 64}, granted_permissions=[], created_at=NOW)
        with pytest.raises(StateStoreError, match="decision binding"):
            prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
        saved = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call, turn_id=turn["turn_id"])
        assert prepare_skill(store, skill_spec=skill.skill_spec, invocation=call, turn_id=turn["turn_id"]) == saved
    with AgentStateStoreV2.open(tmp_path, codecs=TURN_TEST_CODECS, validators=TURN_TEST_VALIDATORS, writable=True) as store:
        assert pending_turn(store.view()) == turn
        plan["nodes"][0]["state"] = "verified"
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan["plan_id"],
                                       nodes=plan["nodes"], created_at=NOW)
        result = skill.execute(store.read_object(saved)["invocation"])
        batch = prepare_skill_execution_batch(store, prepared_ref=saved, result=result, updates=updates)
        store.commit(store.head(), batch)
        assert pending_turn(store.view()) is None
        assert store.view().reference("turn_outcomes", turn["turn_id"]) is not None
        assert skill.call_count == 1 and store.verify()["verdict"] == "passed"


def test_policy_material_compatibility_ignores_only_removed_capability():
    actions = [{"capability_id": "evidence.statement.extract"}]
    expected = [{"material_id": "current", "capability_id": "evidence.statement.extract"}]
    historical = [{"material_id": "old-query-plan", "capability_id": "literature.query.plan"}]
    assert policy_materials_match([*expected, *historical], expected, actions)
    assert not policy_materials_match(
        [*expected, {"material_id": "extra", "capability_id": "evidence.statement.extract"}],
        expected,
        actions,
    )
    assert not policy_materials_match(historical, expected, actions)


def test_policy_selection_commits_only_with_its_actual_response(tmp_path, monkeypatch):
    import json
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.native_policy import NativePolicyModel
    from edara.agent.policy import POLICY_VIEW_V3_SCHEMA, validate_agent_policy_view_v3
    from edara.agent.plan_state import read_plan
    from edara.agent.research_autonomy import default_research_plan_intent, policy_obligation_projection
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY, QUERY_PLAN_CAPABILITY
    from edara.llm.budget import LLMBudgetLedger
    from edara.llm.client import LLMClient
    from test_agent_native_policy import initialize_policy, context_factory
    from test_agent_model_transport import PARAMETERS, response_bytes, fake_http, transport
    from budget_fixture import _policy
    from edara.agent.research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent.evidence_state import EVIDENCE_CODEC, validate_evidence_transition
    from edara.agent.research_evidence_skills import TopicFrameV2Skill
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.skill import SkillRegistry
    from test_agent_research_workspace_v2 import Proposer

    LLMClient.clear_budget()
    try:
        with AgentStateStoreV2.create(tmp_path, codecs=(*TURN_TEST_CODECS, *RESEARCH_EXECUTION_CODECS, EVIDENCE_CODEC),
                validators=TURN_TEST_VALIDATORS | {"research_execution": validate_research_execution_transition, "evidence": validate_evidence_transition},
                source_manifest={"fixture": "Policy selection transaction"}) as store:
            initialize_policy(store, capability=TOPIC_FRAME_CAPABILITY, additional_capabilities=[QUERY_PLAN_CAPABILITY])
            root = read_task_root(store.view())
            workspace = ResearchWorkspaceV2(store, input_refs=[ObjectRef.parse(ref) for ref in root["initial_input_capsules"]])
            loop = NativeResearchLoop(store, registry=SkillRegistry([TopicFrameV2Skill(workspace, Proposer())]))
            loop.initialize_plan(created_at=NOW)
            with pytest.raises(StateStoreError, match="absent plan"):
                loop.initialize_plan(created_at=NOW)
            source = store.head()
            prepared = ResearchEvidenceAgentKernel().prepare_turn(plan=read_plan(store.view()))
            selected = next(action for action in prepared.legal_actions if action["action_type"] == "execute_skill")
            view = validate_agent_policy_view_v3({"schema_version": POLICY_VIEW_V3_SCHEMA,
                "source_state_ref": source.as_dict(),
                **{key: root[key] for key in ("objective", "constraints", "stop_conditions", "uncertainties")},
                "plan_node": {key: prepared.plan_node[key] for key in ("node_id", "state", "capability_id")},
                "observations": [], "legal_actions": list(prepared.legal_actions), "prior_policy_failure": None,
                "remaining_budget": {"cost_microusd": 0, "input_tokens": 1000, "output_tokens": 20,
                                     "model_calls": 1, "steps": 1},
                "research_intent": default_research_plan_intent(),
                "obligations": policy_obligation_projection(prepared.obligation_state)})
            decision = {"schema_version": "edara.agent-policy-decision/v2", "decision_type": "execute_action",
                "selected_action_id": selected["action_id"], "reason_code": "frame_topic", "add_nodes": [], "research_intent": None}
            raw = json.loads(response_bytes())
            raw["choices"][0]["message"]["content"] = json.dumps(decision)
            requests = []
            fake_http(monkeypatch, json.dumps(raw).encode(), requests)
            ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
            model = NativePolicyModel(transport(store, ledger), context_factory=context_factory, parameters=PARAMETERS)
            assert model.decide(view) == decision
            batch = prepare_turn_batch(store, source_state_ref=source, selected_action=selected, created_at=NOW,
                policy_view=view, policy_decision=decision, model_call_id=model.last_call_id)
            received = store.head()
            with pytest.raises(StateStoreError, match="commit together"):
                store.commit(received, batch)
            assert store.head() == received
            loop.select_next(remaining_budget=view["remaining_budget"], created_at=NOW, policy_model=model)
            assert pending_turn(store.view())["policy_decision"] == decision
            assert ModelCallJournal(store).record(model.last_call_id)["phase"] == "committed"
            assert len(requests) == 1 and store.verify()["verdict"] == "passed"
            assert model.pending_view() is None
            assert loop.select_next(remaining_budget={}, created_at=NOW) == pending_turn(store.view())
            loop.execute_pending(created_at=NOW)
            assert pending_turn(store.view()) is None
            states = {node["capability_id"]: node["state"] for node in read_plan(store.view())["nodes"]}
            # Initialization does not prescribe the next research capability.
            assert states == {TOPIC_FRAME_CAPABILITY: "verified"}
            assert len(store.view().references("action_attempts")) == 1
            assert len(requests) == 1 and store.verify()["verdict"] == "passed"
    finally:
        LLMClient.clear_budget()
