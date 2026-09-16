import json
from pathlib import Path
from types import SimpleNamespace

from edara.agent import runtime
from edara.agent.execution_state import read_skill_executions
from edara.agent.plan_state import prepare_plan_updates, read_plan
from edara.agent.research_checkpoint import (
    CODECS as CHECKPOINT_CODECS,
    checkpoint_plan_node,
    export_checkpoint,
    export_checkpoint_v2,
    import_checkpoint,
)
from edara.agent.research_context import evidence_relation_direct_refs
from edara.agent.research_evidence_skills import EVIDENCE_QUERY_CAPABILITY
from edara.agent.research_kernel import ResearchEvidenceAgentKernel
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch
from evidence_fixture import (
    CODECS as EVIDENCE_CODECS,
    VALIDATORS as EVIDENCE_VALIDATORS,
    open_store,
    setup,
    until_review,
)
import runtime_fixture as f


def test_checkpoint_resumes_new_run_at_evidence_statement(tmp_path):
    topic = tmp_path / "topic.md"
    topic.write_text(
        "# Checkpoint test\nUse the verified research prefix.\n",
        encoding="utf-8",
    )
    config = f.configuration("exploratory-experiment")
    config["experiment"]["python_executable"] = str(
        (Path(__file__).parents[1] / ".venv" / "Scripts" / "python.exe")
    )
    config["experiment"]["resource_root"] = str(tmp_path / "resources")
    source = tmp_path / "source"
    with runtime.create_run(
        source,
        topic_path=topic,
        config=config,
        target="exploratory-experiment",
        ports_builder=f.build_ports,
    ) as task:
        for _ in range(80):
            task.loop.step(created_at=runtime.now(), policy_model=task.policy)
            executions = read_skill_executions(task.store.view())
            if any(
                item["skill_invocation"]["capability_id"] == EVIDENCE_QUERY_CAPABILITY
                and item["skill_result"]["status"] == "completed"
                for item in executions
            ):
                break
        else:
            raise AssertionError("Synthetic source did not reach evidence query planning.")
        checkpoint = export_checkpoint(task.store, created_at=runtime.now())

    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(checkpoint, ensure_ascii=False),
        encoding="utf-8",
    )
    target = tmp_path / "target"
    with runtime.create_run(
        target,
        topic_path=topic,
        config=config,
        target="exploratory-experiment",
        checkpoint_path=checkpoint_path,
        ports_builder=f.build_ports,
    ) as task:
        nodes = read_plan(task.store.view())["nodes"]
        assert len(nodes) == 1
        assert nodes[0]["state"] == "ready"
        assert nodes[0]["capability_id"] == "evidence.statement.extract"
        prepared = task.loop.kernel.prepare_native_invocation(
            view=task.store.view(),
            capability_id=nodes[0]["capability_id"],
            plan_node_id=nodes[0]["node_id"],
        )
        assert set(prepared.inputs) == {
            "atom_set_sha256",
            "evidence_gap_sha256",
            "evidence_plan_sha256",
            "parsed_index_sha256",
        }
        assert task.store.view().reference("research_checkpoints", "current") is not None


def test_relation_review_direct_refs_are_removed_from_retrieval_scope():
    from edara.agent.research_evidence_contracts import (
        build_research_artifact_collection,
    )

    fields = {
        "atom_set_sha256": "a" * 64,
        "evidence_plan_sha256": "b" * 64,
        "statement_index_sha256": "c" * 64,
    }
    statement_item = "d" * 64
    statement_index = build_research_artifact_collection(
        collection_kind="evidence_statements",
        source_sha256="e" * 64,
        items=[statement_item],
    )
    view = SimpleNamespace(
        get=lambda collection, key: {
            "invocation": {
                "capability_id": "evidence.relation.review",
                "inputs": fields,
            }
        },
        reference=lambda collection, key: SimpleNamespace(sha256=key),
        read_object=lambda _: statement_index,
    )

    assert evidence_relation_direct_refs(
        view,
        role="scientific_reviewer",
        invocation_id="invocation",
    ) == set(fields.values()) | {statement_item}


def test_relation_checkpoint_roundtrips_binary_sources_and_resumes(tmp_path):
    source = tmp_path / "source"
    with AgentStateStoreV2.create(
        source,
        codecs=EVIDENCE_CODECS,
        validators=EVIDENCE_VALIDATORS,
        source_manifest={
            "runtime_schema": "edara.agent-runtime/v1",
            "package_sources": {},
        },
    ) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        until_review(store, registry, reviewer)
        checkpoint = export_checkpoint_v2(
            store,
            created_at=runtime.now(),
            resume_capability="evidence.relation.review",
        )

    binary = [
        artifact
        for artifact in checkpoint["artifacts"]
        if artifact["encoding"] == "base64"
    ]
    assert {artifact["kind"] for artifact in binary} == {
        "research_pdf",
        "research_text",
    }
    assert all(artifact["sha256"] for artifact in binary)

    target = tmp_path / "target"
    with AgentStateStoreV2.create(
        target,
        codecs=(*EVIDENCE_CODECS, *CHECKPOINT_CODECS),
        validators=EVIDENCE_VALIDATORS,
        source_manifest={
            "runtime_schema": "edara.agent-runtime/v1",
            "package_sources": {},
        },
    ) as store:
        registry, reviewer, _ = setup(store, initialize=True)
        import_checkpoint(store, checkpoint)
        for artifact in binary:
            ref = store.view().reference(
                "research_artifacts", artifact["sha256"]
            )
            assert ref is not None
            assert (ref.kind, ref.object_schema) == (
                artifact["kind"],
                artifact["object_schema"],
            )
            raw = store.view().read_blob(ref)
            assert len(raw) == ref.size_bytes
        from edara.agent.research_memory_sources import material_catalog

        assert {
            artifact["sha256"] for artifact in binary
        }.isdisjoint(material_catalog(store.view()))

        node = checkpoint_plan_node(checkpoint)
        plan = read_plan(store.view())
        store.commit(
            store.head(),
            CommitBatch(
                prepare_plan_updates(
                    store,
                    expected_head=store.head(),
                    plan_id=plan["plan_id"],
                    nodes=[*plan["nodes"], node],
                    created_at=runtime.now(),
                )
            ),
        )
        prepared = ResearchEvidenceAgentKernel().prepare_native_invocation(
            view=store.view(),
            capability_id=node["capability_id"],
            plan_node_id=node["node_id"],
        )
        assert set(prepared.inputs) == {
            "atom_set_sha256",
            "evidence_plan_sha256",
            "statement_index_sha256",
        }
        from evidence_fixture import execute_node

        execute_node(store, registry, reviewer, node["node_id"])
        from edara.agent.evidence_state import read_evidence

        assert read_evidence(store.view())
