from copy import deepcopy

import pytest

from edara.errors import ArtifactValidationError
from edara.agent.capability_routing import CapabilityRoutingContext
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_proposal_state import PROPOSAL_CODECS
from edara.agent.native_routing import native_routing_context
from edara.agent.plan_state import prepare_plan_updates
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator, _proposal_gap_binding
from edara.agent.proposal_contracts import build_complete_experiment_plan, compile_complete_execution_card
from edara.agent.proposal_skills import EXECUTION_CARD_CAPABILITY
from edara.agent.runtime_config import template
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root
import test_agent_task_state
from test_agent_task_state import payload, NOW
from proposal_fixture import MemoryWorkspace, SOURCE_SNAPSHOT, _complete_experiment_payload, _w11_source_bundle
from test_api_analysis import plan as analysis_plan
from test_subject_api import _collection_plan


def node(name, capability, dependencies=(), state="pending"):
    return dict(node_id=name, capability_id=capability, dependencies=list(dependencies), state=state,
                compatibility_stage_hint=None, legacy_step_id=None)


def test_gap_uses_issue_target_and_rejects_unsupported_or_foreign_evidence():
    bundle = _w11_source_bundle(MemoryWorkspace(), source_snapshot_sha256=SOURCE_SNAPSHOT)
    issue = {"evidence_ids": [bundle["evidence"]["evidence_id"]], "rule_id": "method_evidence_gap"}
    assert _proposal_gap_binding(bundle["view"], [issue]) == ("atom-fixture", "boundary_condition")
    for altered in ({"evidence_ids": []}, {"evidence_ids": ["foreign"]}, {"rule_id": "unknown"}):
        with pytest.raises(ArtifactValidationError):
            _proposal_gap_binding(bundle["view"], [issue | altered])


def test_execution_card_freezes_analysis_and_offers_collection_without_mutating_plan(tmp_path):
    with AgentStateStoreV2.create(
        tmp_path / "subject-route",
        codecs=(*test_agent_task_state.CODECS, *PROPOSAL_CODECS),
        validators=test_agent_task_state.VALIDATORS,
        source_manifest={"fixture": "subject route"},
    ) as store:
        task = payload(store)
        config = template("exploratory-experiment")
        config["network"]["mode"] = "offline"
        config["memory"]["mode"] = "lexical_baseline"
        task["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(config)
        ).as_dict()
        task["allowed_capabilities"] = sorted({"agent.plan.extend", EXECUTION_CARD_CAPABILITY})
        initialize_task(store, task)
        fields = dict(_complete_experiment_payload())
        collection = _collection_plan(repetitions=fields["repetitions"], metrics=fields["metrics"])
        fields.update(execution_target="subject_api", subject_api=collection, analysis_plan=analysis_plan())
        card = compile_complete_execution_card(
            candidate_sha256="a" * 64, method_sha256="b" * 64, evidence_view_sha256="c" * 64,
            experiment_plan=build_complete_experiment_plan(
                candidate_sha256="a" * 64, method_sha256="b" * 64, **fields,
            ),
        )
        card_ref = store.put_object("research_artifact", card)
        store.commit(store.head(), CommitBatch((
            StateUpdate("research_artifacts", card_ref.sha256, card_ref),
        )))
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix("task-")
        store.commit(store.head(), CommitBatch(prepare_plan_updates(
            store, expected_head=store.head(), plan_id=plan_id,
            nodes=[node("card", EXECUTION_CARD_CAPABILITY, state="ready")], created_at=NOW,
        )))
        context = native_routing_context(store.view())
        coordinator = ProposalDesignCoordinator(context)
        before, head = deepcopy(context.plan), store.head()
        execution = {
            "skill_invocation": {"capability_id": EXECUTION_CARD_CAPABILITY, "plan_node_id": "card"},
            "skill_result": {"outputs": {"execution_card_sha256": card_ref.sha256}},
        }
        reduced = coordinator.reduce_execution(context, execution)
        candidates = coordinator.successors(context, execution)
        assert reduced.observations == (card["analysis_plan"],)
        assert not reduced.continuations
        assert [item["capability_id"] for item in candidates] == ["experiment.subject_api.run"]
        assert context.plan == before and store.head() == head
        assert not hasattr(coordinator.workspace, "write_json") and not hasattr(coordinator.state, "commit")
        assert coordinator.owns("proposal.evidence.bind")
        with pytest.raises(ArtifactValidationError, match="another read view"):
            coordinator.prepare_actions(native_routing_context(store.view()))
    with pytest.raises(ArtifactValidationError, match="fixed native"):
        ProposalDesignCoordinator(CapabilityRoutingContext(plan=before, workspace=MemoryWorkspace()))

@pytest.mark.parametrize("original_scope", ["exploratory", "complete"])
def test_experiment_repair_menu_preserves_frozen_scope(tmp_path, original_scope):
    from edara.agent.execution_state import PREPARED_SCHEMA
    from edara.agent.output_feedback import feedback_applicable
    from edara.agent.proposal_kernel import ProposalAgentKernel
    from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill
    from edara.agent.skill_contracts import build_skill_invocation, canonical_sha256
    from edara.agent.store_v2 import ObjectCodec
    from proposal_fixture import FakeProposer

    schema = "fixture.proposal-routing/v1"
    codec = ObjectCodec("fixture_record", schema, lambda value: value, "artifact_json")
    with AgentStateStoreV2.create(
        tmp_path / "experiment-repair-menu",
        codecs=(*test_agent_task_state.CODECS, *PROPOSAL_CODECS, codec),
        validators=test_agent_task_state.VALIDATORS,
        source_manifest={"fixture": "experiment repair menu; no model calls"},
    ) as store:
        task = payload(store)
        task["allowed_capabilities"] = sorted({"agent.plan.extend", EXPERIMENT_DESIGN_CAPABILITY})
        task["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(template("proposal-prefix"))
        ).as_dict()
        initialize_task(store, task)
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix("task-")
        nodes = [
            node("normal", EXPERIMENT_DESIGN_CAPABILITY, state="ready"),
            node("original", EXPERIMENT_DESIGN_CAPABILITY, state="ready"),
            node("repair", EXPERIMENT_DESIGN_CAPABILITY, state="ready"),
        ]
        store.commit(store.head(), CommitBatch(prepare_plan_updates(
            store, expected_head=store.head(), plan_id=plan_id, nodes=nodes, created_at=NOW,
        )))
        source = store.head()
        inputs = dict(
            candidate_sha256="a" * 64, evidence_view_sha256="b" * 64, method_sha256="c" * 64,
            experiment_scope=original_scope, scope_reason="Retain the original bounded decision.",
            policy_view_sha256="d" * 64, scope_state_ref_sha256=canonical_sha256(source.as_dict()),
        )
        spec = MinimumExperimentDesignSkill(MemoryWorkspace(), FakeProposer()).skill_spec
        invocation = build_skill_invocation(
            skill_spec=spec, source_state_ref=source.as_dict(), plan_node_id="original",
            granted_permissions=spec["required_permissions"], inputs=inputs, created_at=NOW,
        )
        prepared_ref = store.put_object("prepared_skill", dict(
            schema_version=PREPARED_SCHEMA, node_ref=store.view().reference("plan_nodes", "original").as_dict(),
            skill_spec=spec, invocation=invocation,
        ))
        # The fixture supplies only the records routing consumes; no journal,
        # transport or scientific execution is needed for this read-only menu.
        feedback = dict(schema_version=schema, feedback_id="feedback-fixture",
                        prepared_ref=prepared_ref.as_dict(), source_state_ref=source.as_dict())
        feedback_ref = store.put_object("fixture_record", feedback)
        request_ref = store.put_object("fixture_record", dict(
            schema_version=schema, feedback_id=feedback["feedback_id"],
        ))
        nodes[1] = dict(nodes[1], state="failed")
        store.commit(store.head(), CommitBatch((
            *prepare_plan_updates(store, expected_head=store.head(), plan_id=plan_id,
                                  nodes=nodes, created_at=NOW),
            StateUpdate("fixture_prepared", "original", prepared_ref),
            StateUpdate("output_feedback", feedback["feedback_id"], feedback_ref),
            StateUpdate("repair_requests", "repair", request_ref),
        )))
        view = store.view()
        assert feedback_applicable(view, feedback, selected_repair_node="repair")
        context = native_routing_context(view)
        before, head = deepcopy(context.plan), store.head()
        original = deepcopy(store.read_object(prepared_ref))
        actions = [action.as_mapping() for action in ProposalDesignCoordinator(context).prepare_actions(context)]
        normal = [action for action in actions if action["plan_node_id"] == "normal"]
        repair = [action for action in actions if action["plan_node_id"] == "repair"]
        assert {action["experiment_scope"] for action in normal} == {"exploratory", "complete"}
        assert len(repair) == 1
        assert (repair[0]["experiment_scope"], repair[0]["scope_reason"]) == (
            original_scope, inputs["scope_reason"],
        )
        frozen = ProposalAgentKernel(context).prepare_native_invocation(
            view=view, capability_id=EXPERIMENT_DESIGN_CAPABILITY, plan_node_id="repair",
        )
        assert frozen.inputs == inputs
        assert store.read_object(prepared_ref) == original
        assert context.plan == before and store.head() == head
        assert not view.references("model_calls") and not view.references("executions")
