from __future__ import annotations

from copy import deepcopy
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.contracts import validate_plan_graph
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, read_plan, validate_plan_transition
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateConflict, StateStoreError

STAMP = "2026-09-05T00:00:00Z"


def node(name, dependencies=(), state="pending"):
    return {"node_id": name, "capability_id": "research.example", "dependencies": list(dependencies),
            "state": state, "compatibility_stage_hint": None, "legacy_step_id": None}


def create(path):
    return AgentStateStoreV2.create(path, codecs=PLAN_CODECS,
        validators={"plan_structure": validate_plan_transition}, source_manifest={"fixture": "plan structure only"})


def update(store, nodes, *, expected=None):
    expected = expected or store.head()
    updates = prepare_plan_updates(store, expected_head=expected, plan_id="plan-fixture", nodes=nodes, created_at=STAMP)
    return store.commit(expected, CommitBatch(updates))


def test_incremental_plan_keeps_unchanged_prefix_without_full_graph_objects(tmp_path):
    with create(tmp_path) as store:
        first = update(store, [node("first", state="ready"), node("second", ["first"])])
        fixed = store.view(first)
        second_ref = fixed.reference("plan_nodes", "second")
        second = update(store, [node("first", state="verified"), node("second", ["first"])])
        assert store.view().reference("plan_nodes", "second") == second_ref
        assert read_plan(fixed)["nodes"][0]["state"] == "ready"
        assert read_plan(store.view())["previous_state"] == first.as_dict()
        event = store._event(second.sequence)[1]
        assert [(u["collection"], u["key"]) for u in event["updates"]] == [("plan", "current"), ("plan_nodes", "first")]
        assert store._connection.execute("SELECT DISTINCT kind FROM objects ORDER BY kind").fetchall() == [("plan_header",), ("plan_node",)]
        assert store.verify()["verdict"] == "passed"
        changed = read_plan(store.view())
        changed["nodes"][0]["state"] = "failed"
        assert read_plan(store.view())["nodes"][0]["state"] == "verified"
    with AgentStateStoreV2.open(tmp_path, codecs=PLAN_CODECS,
            validators={"plan_structure": validate_plan_transition}, expected_head=second) as store:
        assert read_plan(store.view())["revision"] == 2
        with pytest.raises(ArtifactValidationError):
            validate_plan_graph(read_plan(store.view()))


@pytest.mark.parametrize("mutation", ["identity", "remove", "invalidated_dependency", "cycle"])
def test_plan_changes_preserve_identity_and_dependency_closure(tmp_path, mutation):
    with create(tmp_path) as store:
        nodes = [node("first", state="ready"), node("second", ["first"])]
        head = update(store, nodes)
        changed = deepcopy(nodes)
        if mutation == "identity":
            changed[0]["capability_id"] = "research.other"
        elif mutation == "remove":
            changed.pop()
        elif mutation == "invalidated_dependency":
            changed[0]["state"] = "invalidated"
        else:
            changed[0]["dependencies"] = ["second"]
        with pytest.raises(ArtifactValidationError):
            update(store, changed)
        assert store.head() == head
        assert store.verify()["verdict"] == "passed"


def test_invalidated_suffix_cannot_revive_and_stale_source_cannot_commit(tmp_path):
    with create(tmp_path) as store:
        first = update(store, [node("first", state="ready"), node("second", ["first"])])
        retired = [node("first", state="invalidated"), node("second", ["first"], "invalidated")]
        update(store, retired)
        with pytest.raises(StateStoreError, match="revived"):
            update(store, [node("first", state="ready"), node("second", ["first"])])
        with pytest.raises(StateConflict):
            update(store, [node("first", state="verified"), node("second", ["first"])], expected=first)
        assert [n["state"] for n in read_plan(store.view())["nodes"]] == ["invalidated", "invalidated"]
        assert store.verify()["verdict"] == "passed"


def test_plan_preparation_requires_the_registered_structural_validator(tmp_path):
    with AgentStateStoreV2.create(tmp_path, codecs=PLAN_CODECS,
            validators={"fixture": lambda *_: None}, source_manifest={"fixture": "missing validator"}) as store:
        with pytest.raises(StateStoreError, match="lacks"):
            prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture",
                                 nodes=[node("first")], created_at=STAMP)


def test_w11_kernel_uses_projected_plan_without_a_v1_snapshot(tmp_path):
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel, minimum_research_evidence_nodes

    with create(tmp_path) as store:
        nodes = minimum_research_evidence_nodes()
        nodes[0]["state"] = "ready"
        update(store, nodes)
        projected = read_plan(store.view())
        legacy = {k: v for k, v in projected.items() if k != "previous_state"}
        legacy.update(schema_version="edara.agent-plan-graph/v1", previous_plan=None)
        kernel = ResearchEvidenceAgentKernel()
        assert kernel.prepare_turn(plan=projected) == kernel.prepare_turn(plan=legacy)
        assert not (tmp_path / "control/agent/v1").exists()
        projected["nodes"][0]["dependencies"] = ["unknown-node"]
        with pytest.raises(ArtifactValidationError):
            kernel.prepare_turn(plan=projected)
