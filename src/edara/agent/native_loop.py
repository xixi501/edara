from __future__ import annotations

from .call_journal import ModelCallJournal, validate_call_transition
from .evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from .execution_state import prepare_skill, read_skill_executions, validate_execution_transition
from .plan_state import read_plan, prepare_plan_updates, validate_plan_transition
from .research_kernel import ResearchEvidenceAgentKernel, minimum_research_evidence_nodes
from .research_autonomy import default_research_plan_intent, policy_obligation_projection
from .policy import POLICY_VIEW_V3_SCHEMA, validate_agent_policy_view_v3
from .research_execution_state import prepare_research_execution_batch, validate_research_execution_transition
from .skill_contracts import build_skill_invocation
from .store_v2 import CommitBatch, ObjectRef, StateStoreError
from .task_state import read_task_root, validate_task_transition
from .turn_state import pending_turn, prepare_turn_batch, validate_turn_transition

class NativeResearchLoop:
    """Selection and completion remain Kernel-owned; this executes one pending turn.

The run factory supplies frozen Skills, model ports and external resource limits.
No writer fallback, implicit provider creation, or unbounded run loop is provided.
    """

    def __init__(self, store, *, registry, model_ports=()):
        required = (validate_task_transition, validate_plan_transition, validate_execution_transition,
                    validate_research_execution_transition, validate_turn_transition, validate_call_transition, validate_evidence_transition)
        if any(validator not in store._validators.values() for validator in required):
            raise StateStoreError("Native research loop lacks its required state validators.")
        if store._codecs.get((EVIDENCE_CODEC.kind, EVIDENCE_CODEC.schema)) != EVIDENCE_CODEC:
            raise StateStoreError("Native research loop lacks its Evidence codec.")
        self.store, self.registry = store, registry
        self.model_ports = tuple(model_ports)
        self.kernel = ResearchEvidenceAgentKernel()

    def initialize_plan(self, *, created_at):
        view = self.store.view()
        if read_plan(view) is not None:
            raise StateStoreError("Native research initialization requires an absent plan.")
        root = read_task_root(view)
        frame, query = minimum_research_evidence_nodes()
        frame["state"] = "ready"
        updates = prepare_plan_updates(self.store, expected_head=view.state_ref,
            plan_id="plan-" + root["task_id"].removeprefix("task-"), nodes=[frame, query], created_at=created_at)
        return self.store.commit(view.state_ref, CommitBatch(updates, reason="research_plan_initialized"))

    def select_next(self, *, remaining_budget, created_at, policy_model=None):
        view = self.store.view()
        pending = pending_turn(view)
        if pending is not None:
            return pending
        if (set(remaining_budget) != {"cost_microusd", "input_tokens", "output_tokens", "model_calls", "steps"}
                or any(type(value) is not int or value < 0 for value in remaining_budget.values())
                or remaining_budget["steps"] == 0):
            raise StateStoreError("Native selection requires remaining step budget.")
        plan = read_plan(view)
        if plan is None:
            raise StateStoreError("Initialize the native research plan before selecting work.")
        prepared = self.kernel.prepare_turn(plan=plan)
        if prepared.auto_action is not None:
            batch = prepare_turn_batch(self.store, source_state_ref=view.state_ref, created_at=created_at,
                selected_action=prepared.auto_action, auto_rule_id=prepared.auto_rule_id)
            self.store.commit(view.state_ref, batch)
        else:
            if policy_model is None:
                raise StateStoreError("A scientific choice requires the run's explicit Policy model.")
            root = read_task_root(view)
            fields = ("observation_id", "plan_node_id", "status", "outcome", "failure_class",
                      "reason_code", "outputs", "evidence_status")
            observations = [{key: item["observation"][key] for key in fields}
                            for item in read_skill_executions(view)[-8:]]
            saved_view = policy_model.pending_view()
            policy_view = saved_view or validate_agent_policy_view_v3({"schema_version": POLICY_VIEW_V3_SCHEMA,
                "source_state_ref": view.state_ref.as_dict(),
                **{key: root[key] for key in ("objective", "constraints", "stop_conditions", "uncertainties")},
                "plan_node": {key: prepared.plan_node[key] for key in ("node_id", "capability_id", "state")},
                "observations": observations, "legal_actions": list(prepared.legal_actions),
                "remaining_budget": dict(remaining_budget), "prior_policy_failure": None,
                "research_intent": default_research_plan_intent(),
                "obligations": policy_obligation_projection(prepared.obligation_state)})
            decision = policy_model.decide(policy_view)
            selected = next(action for action in policy_view["legal_actions"]
                            if action["action_id"] == decision["selected_action_id"])
            from .store_v2 import StateRef

            batch = prepare_turn_batch(self.store, source_state_ref=StateRef.parse(policy_view["source_state_ref"]), created_at=created_at,
                selected_action=selected, policy_view=policy_view, policy_decision=decision,
                model_call_id=policy_model.last_call_id)
            ModelCallJournal(self.store).commit_science(policy_model.last_call_id, batch.updates,
                audit_refs=batch.audit_refs, expected_head=self.store.head())
        return pending_turn(self.store.view())

    def execute_pending(self, *, created_at):
        view = self.store.view()
        turn = pending_turn(view)
        if turn is None or turn["selected_action"]["action_type"] != "execute_skill":
            raise StateStoreError("Native execution requires a durably selected Skill turn.")
        selected = turn["selected_action"]
        skill = self.registry.resolve(selected["capability_id"])
        prepared_ref = view.reference("turn_invocations", turn["turn_id"])
        if prepared_ref is None:
            inputs = self.kernel.prepare_native_invocation(view=view, capability_id=selected["capability_id"],
                                                           plan_node_id=selected["plan_node_id"]).inputs
            root = read_task_root(view)
            permissions = skill.skill_spec["required_permissions"]
            if any(root["permission_ceiling"].get(permission) is not True for permission in permissions):
                raise StateStoreError("Selected Skill exceeds the task permission ceiling.")
            invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=view.state_ref.as_dict(),
                plan_node_id=selected["plan_node_id"], granted_permissions=permissions, inputs=inputs, created_at=created_at)
            prepared_ref = prepare_skill(self.store, skill_spec=skill.skill_spec, invocation=invocation, turn_id=turn["turn_id"])
        prepared = self.store.read_object(prepared_ref)
        if prepared["skill_spec"] != skill.skill_spec:
            raise StateStoreError("Resumed Skill differs from its durable preparation.")
        invocation = prepared["invocation"]
        for model in self.model_ports:
            model.bind_execution(invocation["invocation_id"])
        result = skill.execute(invocation)
        source = self.store.head()
        batch = prepare_research_execution_batch(self.store, prepared_ref=prepared_ref, result=result)
        calls = []
        for key, ref in self.store.view().references("model_calls"):
            record = self.store.read_object(ref)
            request = self.store.read_object(ObjectRef.parse(record["request_ref"]))
            if request["operation_id"].startswith(invocation["invocation_id"] + ":model:"):
                calls.append(key)
        if calls:
            return ModelCallJournal(self.store).commit_science(calls, batch.updates,
                audit_refs=batch.audit_refs, expected_head=source)
        return self.store.commit(source, batch)
