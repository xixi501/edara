from __future__ import annotations

from copy import deepcopy
import pytest
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_budget_state import AUTHORIZATION_SCHEMA, validate_model_budget_transition
from edara.agent.store_v2 import digest
from edara.agent.call_journal import CALL_CODECS, ModelCallJournal, validate_call_transition
from edara.agent.execution_state import EXECUTION_CODECS, prepare_skill, validate_execution_transition
from edara.agent.kernel_contracts import derive_task_id, validate_task_root
from edara.agent.plan_state import PLAN_CODECS, prepare_plan_updates, validate_plan_transition
from edara.agent.research_memory import CAPSULE_CODEC, validate_context_transition
from edara.agent.research_workspace_v2 import RESEARCH_CODECS
from edara.agent.skill import FakeSkillAdapter
from edara.agent.skill_contracts import build_skill_invocation, build_skill_spec
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateStoreError, StateUpdate
from edara.agent.task_state import TASK_CODECS, TASK_SCHEMA, CAPSULE_SCHEMA, CAPSULE_FIELDS, initialize_task, read_task_root, validate_task_root_v2, validate_task_transition
from edara.errors import ArtifactValidationError
from test_agent_kernel_contracts import _task_root, NOW
from test_agent_research_workspace_v2 import topic
from test_agent_call_journal import capsule as fixture_capsule

MODEL_IDENTITY = {"adapter_id": "fake-model", "model_id": "fake-only", "provider_endpoint_id": "offline"}


def capsule(store):
    value = fixture_capsule(store)
    value["model_identity"] = MODEL_IDENTITY
    value["capsule_sha256"] = digest({k: v for k, v in value.items() if k != "capsule_sha256"})
    return value


CODECS = (*TASK_CODECS, *RESEARCH_CODECS, *PLAN_CODECS, *EXECUTION_CODECS, *CALL_CODECS, CAPSULE_CODEC)


VALIDATORS = {"task": validate_task_transition, "plan": validate_plan_transition,
              "execution": validate_execution_transition, "calls": validate_call_transition,
              "context": validate_context_transition, "model_budget": validate_model_budget_transition}


def create(path):
    return AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS,
                                   source_manifest={"fixture": "native task authority"})


def payload(store, *, allow_models=False):
    root = _task_root()
    root["schema_version"] = TASK_SCHEMA
    root["initial_input_capsules"] = [store.put_object("research_artifact", topic()).as_dict()]
    for field in CAPSULE_FIELDS:
        root[field] = store.put_blob("run_capsule", CAPSULE_SCHEMA, field.encode()).as_dict()
    if allow_models:
        root["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes({
            "schema_version": AUTHORIZATION_SCHEMA, "billing_policy_sha256": None, "roles": {"proposer": {
                "base_url": "https://provider.test/v1", "billing_mode": "unpriced_authorized",
                "identity": MODEL_IDENTITY, "max_calls": 1, "max_input_tokens": 1000,
                "max_output_tokens": 100, "request_input_token_bound": 500, "request_output_token_bound": 20,
            }}})).as_dict()
        root["hard_budget"]["max_input_tokens"] = 1000
        root["hard_budget"]["max_output_tokens"] = 100
    root["allowed_capabilities"] = sorted(["agent.plan.extend", FakeSkillAdapter().skill_spec["capability_id"]])
    root["permission_ceiling"]["model_calls"] = allow_models
    root["hard_budget"]["max_model_calls"] = 1 if allow_models else 0
    return root


def plan_updates(store, root, *, capability=None, count=1):
    capability = capability or FakeSkillAdapter().skill_spec["capability_id"]
    return prepare_plan_updates(store, expected_head=store.head(),
        plan_id="plan-" + root["task_id"].removeprefix("task-"), created_at=NOW,
        nodes=[{"node_id": f"node-{i}", "capability_id": capability, "dependencies": [], "state": "ready",
                "compatibility_stage_hint": None, "legacy_step_id": None} for i in range(count)])


def test_native_task_is_immutable_content_bound_and_reopens_without_v1(tmp_path):
    with create(tmp_path) as store:
        head = initialize_task(store, payload(store))
        view = store.view()
        root = read_task_root(view)
        assert root["task_id"] == derive_task_id(root)
        assert all("path" not in root[field] for field in CAPSULE_FIELDS)
        assert view.read_blob(store.object_ref(root["config_capsule"]["sha256"])) == b"config_capsule"
        with pytest.raises(ArtifactValidationError, match="schema"):
            validate_task_root(root)
        changed = deepcopy(root)
        changed["permission_ceiling"]["network"] = True
        with pytest.raises(ArtifactValidationError, match="exact content"):
            validate_task_root_v2(changed)
        with pytest.raises(StateStoreError, match="once"):
            initialize_task(store, root)
        assert store.head() == head
        assert store.verify()["verdict"] == "passed"
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS, expected_head=head) as store:
        assert read_task_root(store.view()) == root
    assert not (tmp_path / "control/agent/v1").exists()


def test_task_authority_rejects_undeclared_capability_inputs_and_node_budget(tmp_path):
    with create(tmp_path) as store:
        initialize_task(store, payload(store))
        root = read_task_root(store.view())
        for updates, message in [
            (plan_updates(store, root, capability="unauthorized.execute"), "allowlist"),
            (plan_updates(store, root, count=5), "plan-node budget"),
            ((StateUpdate("inputs", "extra", store.put_object("research_artifact", topic())),), "cannot change"),
        ]:
            with pytest.raises(StateStoreError, match=message):
                store.commit(store.head(), CommitBatch(updates))
        store.commit(store.head(), CommitBatch(plan_updates(store, root)))
        skill = FakeSkillAdapter()
        spec = skill.skill_spec
        call = build_skill_invocation(skill_spec=spec, source_state_ref=store.head().as_dict(),
            plan_node_id="node-0", inputs={"subject_sha256": "a" * 64}, granted_permissions=[], created_at=NOW)
        prepare_skill(store, skill_spec=spec, invocation=call)
        assert store.verify()["verdict"] == "passed"


def test_task_permission_ceiling_prevents_preparing_a_privileged_skill(tmp_path):
    with create(tmp_path) as store:
        initialize_task(store, payload(store))
        root = read_task_root(store.view())
        original = FakeSkillAdapter().skill_spec
        spec = build_skill_spec(**{k: original[k] for k in (
            "skill_id", "skill_version", "capability_id", "input_schema", "output_schema",
            "evidence_requirement", "failure_classes", "idempotency", "compensation_action")},
            required_permissions=["network"])
        store.commit(store.head(), CommitBatch(plan_updates(store, root)))
        call = build_skill_invocation(skill_spec=spec, source_state_ref=store.head().as_dict(),
            plan_node_id="node-0", inputs={"subject_sha256": "a" * 64}, granted_permissions=["network"], created_at=NOW)
        with pytest.raises(StateStoreError, match="permission exceeds"):
            prepare_skill(store, skill_spec=spec, invocation=call)
        assert store.view().references("skill_invocations") == ()


@pytest.mark.parametrize("authorized", [False, True])
def test_model_permission_and_call_limit_survive_reopen(tmp_path, authorized):
    with create(tmp_path) as store:
        initialize_task(store, payload(store, allow_models=authorized))
        journal = ModelCallJournal(store)
        if not authorized:
            with pytest.raises(StateStoreError, match="authorize model"):
                journal.prepare("first", capsule(store), parameters={"max_tokens": 20})
            return
        journal.prepare("first", capsule(store), parameters={"max_tokens": 20})
        head = store.head()
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS,
            writable=True, expected_head=head) as store:
        with pytest.raises(StateStoreError, match="model-call budget"):
            ModelCallJournal(store).prepare("second", capsule(store), parameters={"max_tokens": 20})
        assert len(store.view().references("model_calls")) == 1
        assert store.head() == head and store.verify()["verdict"] == "passed"


def test_native_task_rejects_cross_run_and_nonindependent_identity(tmp_path):
    with create(tmp_path) as store:
        root = payload(store)
        root["config_capsule"]["run_id"] = "another-run"
        with pytest.raises(StateStoreError, match="more than one run"):
            initialize_task(store, root)
        root = payload(store)
        root["reviewer_identity"] = root["policy_identity"]
        with pytest.raises(ArtifactValidationError, match="independent"):
            initialize_task(store, root)
        assert store.head().sequence == 0


def test_w11_kernel_prepares_topic_inputs_through_fixed_readonly_routing(tmp_path, monkeypatch):
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.research_evidence_skills import TopicFrameV2Skill
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
    from edara.agent.native_routing import native_routing_context
    from test_agent_research_workspace_v2 import Proposer

    with create(tmp_path) as store:
        task = payload(store)
        input_ref = ObjectRef.parse(task["initial_input_capsules"][0])
        workspace = ResearchWorkspaceV2(store, input_refs=[input_ref])
        skill = TopicFrameV2Skill(workspace, Proposer())
        capability = skill.skill_spec["capability_id"]
        task["allowed_capabilities"] = sorted(["agent.plan.extend", capability])
        task["permission_ceiling"].update({name: True for name in skill.skill_spec["required_permissions"]})
        # The injected proposer is deterministic and consumes no model/network calls.
        task["permission_ceiling"]["model_calls"] = False
        initialize_task(store, task)
        root = read_task_root(store.view())
        store.commit(store.head(), CommitBatch(plan_updates(store, root, capability=capability)))
        view = store.view()
        context = native_routing_context(view)
        assert not hasattr(context.store, "commit") and not hasattr(context.workspace, "write_json")
        prepared = ResearchEvidenceAgentKernel().prepare_native_invocation(
            view=view, capability_id=capability, plan_node_id="node-0")
        assert prepared.inputs == {"topic_sha256": input_ref.sha256}
        old_head = context.head
        store.commit(store.head(), CommitBatch((StateUpdate("research_artifacts", input_ref.sha256, input_ref),)))
        assert context.store.view.state_ref == view.state_ref != store.head()
        copied = context.workspace.read_json(input_ref.sha256)
        copied.clear()
        assert context.workspace.read_json(input_ref.sha256) == topic()
        context.store.validate_context(context)
        assert context.head == old_head
        with pytest.raises(ArtifactValidationError, match="focused ready"):
            ResearchEvidenceAgentKernel().prepare_native_invocation(
                view=view, capability_id=capability, plan_node_id="absent")
