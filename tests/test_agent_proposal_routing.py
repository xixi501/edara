from copy import deepcopy
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.capability_routing import CapabilityRoutingContext
from edara.agent.native_routing import native_routing_context
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator, _proposal_gap_binding
from edara.agent.plan_state import prepare_plan_updates
from edara.agent.store_v2 import CommitBatch
from edara.agent.task_state import initialize_task, read_task_root
from test_agent_task_state import create, payload, NOW
from proposal_fixture import MemoryWorkspace, _w11_source_bundle, SOURCE_SNAPSHOT


def node(name, capability, dependencies=(), state="pending"):
    return dict(node_id=name, capability_id=capability, dependencies=list(dependencies), state=state,
                compatibility_stage_hint=None, legacy_step_id=None)


@pytest.mark.parametrize("namespace,invalidated,next_capability", [
    ("hypothesis", {"review", "method", "experiment", "revise"}, "proposal.hypothesis.select"),
    ("method", {"method", "experiment", "revise"}, "proposal.design.review"),
    ("experiment", {"experiment", "revise"}, "proposal.design.review"),
])
def test_revision_preserves_exact_prefix_without_writing(tmp_path, namespace, invalidated, next_capability):
    with create(tmp_path) as store:
        nodes = [node("evidence", "evidence.graph.build"), node("anchor", "proposal.problem.anchor", ["evidence"]),
            node("review", "proposal.hypothesis.review", ["anchor"]), node("method", "proposal.method.design", ["review"]),
            node("experiment", "proposal.experiment.minimum.design", ["method"]),
            node("revise", "proposal.design.revise", ["experiment"])]
        task = payload(store)
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.runtime_config import template
        from edara.agent.task_state import CAPSULE_SCHEMA
        task["config_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA,
            canonical_json_bytes(template("proposal-prefix"))).as_dict()
        task["hard_budget"]["max_plan_nodes"] = len(nodes)
        task["allowed_capabilities"] = sorted({"agent.plan.extend", *(item["capability_id"] for item in nodes)})
        initialize_task(store, task)
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix("task-")
        # A plan-structure fixture, without scientific execution authority.
        for state in ("pending", "verified"):
            for item in nodes: item["state"] = state
            store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
                plan_id=plan_id, nodes=nodes, created_at=NOW)))
        context = native_routing_context(store.view())
        coordinator = ProposalDesignCoordinator(context)
        from edara.agent.proposal_kernel import ProposalAgentKernel
        turn = ProposalAgentKernel(context).prepare_turn(plan=context.plan)
        assert {item["action_type"] for item in turn.legal_actions} == {"propose_finish", "pause"}
        before, head = deepcopy(context.plan), store.head()
        reduced = coordinator.revision_reduction(context, node_id="revise", attempt_sha256="c" * 64, namespaces={namespace})
        assert set(reduced.invalidation_candidates) == invalidated
        assert reduced.continuations[0]["capability_id"] == next_capability
        assert context.plan == before and store.head() == head
        assert not hasattr(coordinator.workspace, "write_json") and not hasattr(coordinator.state, "commit")
        assert coordinator.owns("proposal.evidence.bind")  # Native T6 binding has a real Skill and gate.
        with pytest.raises(ArtifactValidationError, match="another read view"):
            coordinator.prepare_actions(native_routing_context(store.view()))
    with pytest.raises(ArtifactValidationError, match="fixed native"):
        ProposalDesignCoordinator(CapabilityRoutingContext(plan=before, workspace=MemoryWorkspace()))


def test_gap_uses_issue_target_and_rejects_unsupported_or_foreign_evidence():
    bundle = _w11_source_bundle(MemoryWorkspace(), source_snapshot_sha256=SOURCE_SNAPSHOT)
    issue = {"evidence_ids": [bundle["evidence"]["evidence_id"]], "rule_id": "method_evidence_gap"}
    assert _proposal_gap_binding(bundle["view"], [issue]) == ("atom-fixture", "boundary_condition")
    for altered in ({"evidence_ids": []}, {"evidence_ids": ["foreign"]}, {"rule_id": "unknown"}):
        with pytest.raises(ArtifactValidationError):
            _proposal_gap_binding(bundle["view"], [issue | altered])
