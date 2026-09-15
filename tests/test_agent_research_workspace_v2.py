from __future__ import annotations

import hashlib
import pytest
from edara.agent.contracts import canonical_json_bytes
from edara.agent.execution_state import EXECUTION_CODECS, prepare_skill, commit_skill_execution, read_skill_executions, validate_execution_transition
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, read_plan, validate_plan_transition
from edara.agent.research_contracts import build_research_scope
from edara.agent.research_evidence_skills import (TopicFrameV2Skill, build_research_topic_input,
    RESEARCH_TOPIC_INPUT_SCHEMA_V3, validate_research_topic_input)
from edara.agent.research_workspace_v2 import RESEARCH_CODECS, ResearchWorkspaceV2
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateStoreError, StateUpdate

def fixture_validator(_view, _batch):
    # These tests accept artifact persistence only, never scientific Evidence.
    pass


def create(path):
    return AgentStateStoreV2.create(path, codecs=(*RESEARCH_CODECS, *PLAN_CODECS, *EXECUTION_CODECS),
        validators={"artifact_fixture": fixture_validator, "plan": validate_plan_transition,
                    "execution": validate_execution_transition}, source_manifest={"fixture": "native artifact IO"})


def topic():
    text = "Study bounded test-time error correction."
    return build_research_topic_input(topic="Error correction", intent="Identify the failure boundary",
        source_id="fixture-topic", source_sha256=hashlib.sha256(text.encode()).hexdigest(), source_text=text)


def test_topic_can_carry_user_reference_leads_without_promoting_them_to_evidence():
    text = "Study risk forecasting.\nSee https://arxiv.org/abs/1234.5678 and https://github.com/example/project"
    value = build_research_topic_input(topic="Risk forecasting", intent="Compare aggregation",
        source_id="fixture-topic-refs", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text, references=[
            {"url": "https://arxiv.org/abs/1234.5678", "kind": "paper", "note": "reference"},
            {"url": "https://github.com/example/project", "kind": "project", "note": "reference"},
        ])
    assert value["schema_version"] == RESEARCH_TOPIC_INPUT_SCHEMA_V3
    assert len(validate_research_topic_input(value)["references"]) == 2


class Proposer:
    def frame(self, source):
        return build_research_scope(topic=source["topic"], intent=source["intent"],
            objects=["iterative model"], tasks=["error correction"], methods=["bounded correction"],
            mechanisms=["contraction"], constraints=["fixed weights"], unknowns=["failure boundary"],
            include=["source evidence"], exclude=["training changes"]), None, {
                "cost_microusd": 0, "executor_calls": 1, "model_calls": 0, "network_requests": 0}


def test_topic_skill_persists_native_objects_without_invoking_v1_writer(tmp_path, monkeypatch):
    from edara.agent.research_workspace_v2 import ResearchArtifactReadView
    from edara.agent.research_capability_routing import execution_history, outputs_by_node, latest_output


    with create(tmp_path) as store:
        source_ref = store.put_object("research_artifact", topic())
        head = store.commit(store.head(), CommitBatch((StateUpdate("inputs", "topic", source_ref),)))
        workspace = ResearchWorkspaceV2(store, input_refs=[source_ref])
        skill = TopicFrameV2Skill(workspace, Proposer())
        nodes = [{"node_id": "frame-topic", "capability_id": skill.skill_spec["capability_id"], "dependencies": [],
                  "state": "ready", "compatibility_stage_hint": None, "legacy_step_id": None}]
        plan_updates = prepare_plan_updates(store, expected_head=head, plan_id="plan-fixture", nodes=nodes,
                                           created_at="2026-09-05T00:00:00Z")
        head = store.commit(head, CommitBatch(plan_updates))
        call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=head.as_dict(),
            plan_node_id="frame-topic", granted_permissions=skill.skill_spec["required_permissions"],
            inputs={"topic_sha256": source_ref.sha256}, created_at="2026-09-05T00:00:00Z")
        prior_view = store.view()
        prior_artifacts = ResearchArtifactReadView(prior_view)
        prepared_ref = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
        result = skill.execute(call)
        assert result["status"] == "completed" and result["evidence_status"] == "not_assessed"
        digest = result["outputs"]["scope_sha256"]
        scope = workspace.read_json(digest)
        assert hashlib.sha256(canonical_json_bytes(scope)).hexdigest() == digest
        ref = ObjectRef.parse(workspace.write_json(scope))
        assert "path" not in ref.as_dict()
        pending = store.view(staged_refs=(ref,))
        pending_artifacts = ResearchArtifactReadView(pending, staged_refs=(ref,))
        assert pending_artifacts.read_json(digest) == scope
        assert pending.reference("research_artifacts", digest) is None
        with pytest.raises(StateStoreError, match="fixed read scope"):
            store.view().read_object(ref)
        with pytest.raises(StateStoreError, match="fixed read scope"):
            ResearchArtifactReadView(prior_view, staged_refs=(ref,))
        pending_artifacts.read_json(digest)["objects"].clear()
        assert pending_artifacts.read_json(digest) == scope
        nodes[0]["state"] = "verified"
        plan_updates = prepare_plan_updates(store, expected_head=store.head(), plan_id="plan-fixture", nodes=nodes,
                                           created_at="2026-09-05T00:00:00Z")
        committed = commit_skill_execution(store, prepared_ref=prepared_ref, result=result, expected_head=store.head(),
            updates=(*plan_updates, StateUpdate("research_artifacts", digest, ref)))
        assert read_plan(store.view())["nodes"][0]["state"] == "verified"
        assert read_skill_executions(store.view())[0]["skill_invocation"] == call
        assert execution_history(prior_view) == []
        with pytest.raises(StateStoreError, match="fixed routing view"):
            prior_artifacts.read_json(digest)
        current_view = store.view()
        artifacts = ResearchArtifactReadView(current_view)
        assert artifacts.state_ref == committed
        assert artifacts.read_json(digest) == scope
        assert not hasattr(artifacts, "store") and not hasattr(artifacts, "write_json")
        copied = artifacts.read_json(digest)
        copied.clear()
        assert artifacts.read_json(digest) == scope
        assert outputs_by_node(current_view)["frame-topic"]["scope_sha256"] == digest
        assert latest_output(current_view, skill.skill_spec["capability_id"], "scope_sha256") == digest
        queried = execution_history(current_view)
        queried[0]["skill_result"].clear()
        assert execution_history(current_view)[0]["skill_result"] == result
        assert store.verify()["verdict"] == "passed"
        assert not (tmp_path / "control/agent/v1").exists()
    with AgentStateStoreV2.open(tmp_path, codecs=(*RESEARCH_CODECS, *PLAN_CODECS, *EXECUTION_CODECS),
            validators={"artifact_fixture": fixture_validator, "plan": validate_plan_transition,
                        "execution": validate_execution_transition}, expected_head=committed) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[source_ref])
        assert workspace.read_topic(source_ref.sha256) == topic()
        assert workspace.read_json(digest) == scope


def test_topic_skill_carries_reference_leads_into_scope_as_unverified(tmp_path):
    text = "Study risk forecasting.\nhttps://arxiv.org/abs/1234.5678"
    captured = build_research_topic_input(
        topic="Risk forecasting", intent="Compare aggregation", source_id="fixture-topic-lead",
        source_sha256=hashlib.sha256(text.encode()).hexdigest(), source_text=text,
        references=[{"url": "https://arxiv.org/abs/1234.5678", "kind": "paper", "note": "lead"}],
    )
    with create(tmp_path) as store:
        source_ref = store.put_object("research_artifact", captured)
        workspace = ResearchWorkspaceV2(store, input_refs=[source_ref])
        skill = TopicFrameV2Skill(workspace, Proposer())
        invocation = build_skill_invocation(
            skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id="frame-reference-lead",
            granted_permissions=skill.skill_spec["required_permissions"],
            inputs={"topic_sha256": source_ref.sha256}, created_at="2026-09-05T00:00:00Z",
        )
        result = skill.execute(invocation)
        scope = workspace.read_json(result["outputs"]["scope_sha256"])
        assert scope["schema_version"] == "edara.research-scope/v2"
        assert scope["reference_leads"] == [{
            "url": "https://arxiv.org/abs/1234.5678", "kind": "paper", "note": "lead",
            "status": "unverified_user_lead",
        }]
        assert "evidence" not in scope


def test_native_sources_reuse_verified_blob_files_and_reject_corruption(tmp_path):
    with create(tmp_path) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[])
        raw = b"%PDF-1.7\nfixture bytes only, no parser acceptance"
        ref = ObjectRef.parse(workspace.write_bytes(raw, suffix="pdf"))
        path = workspace.byte_path(ref.sha256, suffix="pdf")
        assert path == store._blob_path(ref.sha256) and path.read_bytes() == raw
        assert workspace.read_bytes(ref.sha256, suffix="pdf") == raw
        with pytest.raises(StateStoreError, match="format"):
            workspace.read_bytes(ref.sha256, suffix="txt")
        with pytest.raises(StateStoreError, match="JSON"):
            workspace.read_json(ref.sha256)
        path.write_bytes(b"damaged")
        with pytest.raises(StateStoreError):
            workspace.byte_path(ref.sha256, suffix="pdf")
        assert not (store.root / "runtime-artifacts").exists()


def test_native_workspace_rejects_unregistered_json_and_uncaptured_topics(tmp_path):
    with create(tmp_path) as store:
        workspace = ResearchWorkspaceV2(store, input_refs=[])
        with pytest.raises(StateStoreError, match="Unregistered"):
            workspace.write_json({"schema_version": "fixture.unregistered/v1"})
        ref = store.put_object("research_artifact", topic())
        with pytest.raises(StateStoreError, match="captured"):
            workspace.read_topic(ref.sha256)
        with pytest.raises(StateStoreError, match="unavailable"):
            workspace.read_json("0" * 64)
