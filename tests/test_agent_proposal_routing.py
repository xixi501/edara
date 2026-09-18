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
