from __future__ import annotations

from typing import Mapping
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .kernel_contracts import PLANNING_CAPABILITY_ID
from .research_autonomy import derive_research_obligation_state, obligation_state_sha256
from .capability_routing import CapabilityRoutingContext
from .research_capability_routing import build_research_coordinator_registry, research_node as _node
from .research_evidence_skills import FULLTEXT_ACQUIRE_CAPABILITY, PASSAGE_RANK_CAPABILITY, QUERY_PLAN_CAPABILITY, TOPIC_FRAME_CAPABILITY
from .skill_contracts import build_observation, canonical_sha256
from .kernel_types import PreparedAgentTurn, PreparedSkillInvocation, KernelTurnReduction

def minimum_research_evidence_nodes() -> list[dict[str, object]]:
    """Return the only Policy-authored W11 minimum plan extension."""

    frame = _node(TOPIC_FRAME_CAPABILITY, [], "captured-topic")
    query = _node(QUERY_PLAN_CAPABILITY, [str(frame["node_id"])], "initial-query-plan")
    return [frame, query]


class ResearchEvidenceAgentKernel:
    """State-derived legal-action and invocation boundary for W11."""

    kernel_id = "research-evidence-agent-kernel-v1"

    def __init__(self, context=None) -> None:
        self.context = context
        self.coordinators = build_research_coordinator_registry()

    @staticmethod
    def _legal_id(body: Mapping[str, object]) -> str:
        priority = {
            QUERY_PLAN_CAPABILITY: "0",
            FULLTEXT_ACQUIRE_CAPABILITY: "1",
            PASSAGE_RANK_CAPABILITY: "2",
        }.get(str(body.get("capability_id")), "5")
        return f"legal-evidence-{priority}-{canonical_sha256(body)}"

    def prepare_turn(self, *, plan: Mapping[str, object]) -> PreparedAgentTurn:
        if self.context is not None:
            from .discovery_planning import choices, active_discovery
            from .atomization_planning import choices as atom_choices, active_atomization
            from .evidence_planning import choices as evidence_choices, active_supplementation
            if self.context.plan != plan:
                raise ArtifactValidationError('Discovery choices require the fixed current plan.')
            from .output_feedback import repair_choices
            repairs = repair_choices(self.context)
            from .research_design import choices as design_choices
            designs = design_choices(self.context)
            supplement = active_supplementation(self.context)
            selected_material_node = any(
                n['state'] == 'ready' and n['node_id'].startswith(
                    ('node-repair-', 'node-evidence-supplement-')
                ) for n in plan['nodes']
            )
            if active_discovery(plan) or active_atomization(plan) or supplement or repairs or designs or selected_material_node:
                drafts = (evidence_choices(self.context) if supplement else
                          atom_choices(self.context) if active_atomization(plan) else choices(self.context))
                drafts += repairs
                drafts += designs
                if drafts:
                    from .parameterized_planning import catalogue
                    drafts, materials = catalogue(drafts)
                    actions = [{'action_id': a['capability_id'], **a} for a in drafts]
                    focus = sorted(plan['nodes'], key=lambda n: n['node_id'])[0]
                    pause = dict(action_type='pause', capability_id='agent.control.pause',
                                 plan_node_id=focus['node_id'], description='Pause with the current discovery diagnosis.')
                    actions.append({'action_id': pause['capability_id'], **pause})
                    obligations = derive_research_obligation_state(plan)
                    return PreparedAgentTurn(plan_node=focus, legal_actions=tuple(actions),
                        obligation_state_sha256=obligation_state_sha256(obligations), obligation_state=obligations, materials=materials)
                ready = [n for n in plan['nodes'] if n['state'] == 'ready']
                if len(ready) == 1 and ready[0]['node_id'].startswith(
                        ('node-discovery-', 'node-atomization-', 'node-repair-', 'node-evidence-supplement-')):
                    selected = ready[0]
                    obligations = derive_research_obligation_state(plan)
                    return PreparedAgentTurn(plan_node=selected, legal_actions=(),
                        auto_action=dict(action_type='execute_skill', capability_id=selected['capability_id'],
                                         plan_node_id=selected['node_id'], description='Execute the capability already selected by Policy.'),
                        auto_rule_id='policy-selected-discovery-capability-v1',
                        obligation_state_sha256=obligation_state_sha256(obligations), obligation_state=obligations)
        nodes = {str(item["node_id"]): item for item in plan["nodes"]}
        obligation_state = derive_research_obligation_state(plan)
        obligation_sha = obligation_state_sha256(obligation_state)
        routing_context = CapabilityRoutingContext(plan=plan)
        action_drafts = sorted(
            (
                draft
                for coordinator in self.coordinators.coordinators
                for draft in coordinator.prepare_actions(routing_context)
            ),
            key=lambda draft: draft.plan_node_id,
        )
        planning = next(
            (
                item
                for item in plan["nodes"]
                if item["capability_id"] == PLANNING_CAPABILITY_ID
                and item["state"] == "ready"
            ),
            None,
        )
        primary: dict[str, object] | None = None
        if planning is not None:
            frame, query = minimum_research_evidence_nodes()
            policy_nodes = [
                {
                    "node_id": item["node_id"],
                    "capability_id": item["capability_id"],
                    "dependencies": item["dependencies"],
                    "state": "pending",
                }
                for item in (frame, query)
            ]
            primary = {
                "action_type": "propose_plan_delta",
                "capability_id": PLANNING_CAPABILITY_ID,
                "plan_node_id": planning["node_id"],
                "description": "Copy this exact JSON array into add_nodes: "
                + canonical_json_bytes(policy_nodes).decode("utf-8").strip(),
            }
        if primary is None:
            if action_drafts:
                if all(
                    draft.execution_mode in {"kernel_auto", "reviewer_gate"}
                    for draft in action_drafts
                ):
                    selected = action_drafts[0]
                    automatic = {
                        "action_type": "execute_skill",
                        "capability_id": selected.capability_id,
                        "plan_node_id": selected.plan_node_id,
                        "description": (
                            "Execute one dependency-ready deterministic or independently "
                            "reviewed capability without a main-Policy call."
                        ),
                    }
                    return PreparedAgentTurn(
                        plan_node=dict(nodes[selected.plan_node_id]),
                        legal_actions=(),
                        auto_action=automatic,
                        auto_rule_id=(
                            "reviewer-gate-ready-v1"
                            if selected.execution_mode == "reviewer_gate"
                            else "deterministic-obligation-ready-v1"
                        ),
                        obligation_state_sha256=obligation_sha,
                        obligation_state=obligation_state,
                    )
                primary = action_drafts[0].as_mapping()
        active = [
            item
            for item in plan["nodes"]
            if item["state"] not in {"invalidated", "superseded"}
        ]
        if (
            primary is None
            and active
            and all(item["state"] == "verified" for item in active)
        ):
            selected = sorted(active, key=lambda item: str(item["node_id"]))[-1]
            primary = {
                "action_type": "propose_finish",
                "capability_id": "agent.completion.review",
                "plan_node_id": selected["node_id"],
                "description": "Request independent verification of the Stage 0--2 evidence prefix.",
            }
        focus = primary or {
            "action_type": "pause",
            "capability_id": "agent.control.pause",
            "plan_node_id": sorted(nodes)[0],
            "description": "Pause because no legal progress action remains.",
        }
        actions: list[dict[str, object]] = []
        if planning is not None and primary is not None:
            actions.append({"action_id": self._legal_id(primary), **primary})
        elif primary is not None and primary["action_type"] == "propose_finish":
            actions.append({"action_id": self._legal_id(primary), **primary})
        else:
            for draft in action_drafts:
                action = draft.as_mapping()
                actions.append({"action_id": self._legal_id(action), **action})
        pause = {
            "action_type": "pause",
            "capability_id": "agent.control.pause",
            "plan_node_id": focus["plan_node_id"],
            "description": "Pause without executing a capability.",
        }
        actions.append({"action_id": self._legal_id(pause), **pause})
        bound_topic = self.context is not None and len(action_drafts) == 1 and (
            action_drafts[0].capability_id == TOPIC_FRAME_CAPABILITY
        ) and planning is None
        if bound_topic:
            actions = [dict(action, action_id=action['capability_id']) for action in actions]
        return PreparedAgentTurn(
            plan_node=dict(nodes[str(focus["plan_node_id"])]),
            legal_actions=tuple(actions),
            obligation_state_sha256=obligation_sha,
            obligation_state=obligation_state,
            materials=() if bound_topic else None,
        )


    def prepare_native_invocation(self, *, view, capability_id: str, plan_node_id: str) -> PreparedSkillInvocation:
        from .native_routing import native_routing_context

        context = native_routing_context(view)
        ready = [node for node in context.plan["nodes"] if node["node_id"] == plan_node_id
                 and node["capability_id"] == capability_id and node["state"] == "ready"]
        if len(ready) != 1:
            raise ArtifactValidationError("Native research invocation is not the focused ready node.")
        request = view.get('repair_requests', plan_node_id)
        if request is not None:
            from .store_v2 import ObjectRef
            feedback = view.get('output_feedback', request['feedback_id'])
            from .output_feedback import feedback_applicable
            if not feedback_applicable(view, feedback, selected_repair_node=plan_node_id):
                raise ArtifactValidationError('Repair inputs have been resolved or superseded in the current branch.')
            original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
            if original['capability_id'] != capability_id:
                raise ArtifactValidationError('Repair capability differs from its original attempt.')
            return PreparedSkillInvocation(inputs=original['inputs'])
        owner = self.coordinator_for(context, capability_id)
        return PreparedSkillInvocation(inputs=owner.prepare_invocation(context, ready[0]))

    def reduce_native_execution(self, *, view, invocation_id: str, result, output_refs):
        """Derive continuations from a prepared Skill without exposing a writer."""
        from .execution_state import validate_prepared_skill
        from .native_routing import native_routing_context
        from .skill_contracts import validate_skill_result
        from .store_v2 import ObjectRef, StateStoreError

        prepared = view.get("skill_invocations", invocation_id)
        if prepared is None:
            raise StateStoreError("Native reduction lacks its durable Skill preparation.")
        prepared = validate_prepared_skill(prepared)
        call, spec = prepared["invocation"], prepared["skill_spec"]
        if view.reference("plan_nodes", call["plan_node_id"]) != ObjectRef.parse(prepared["node_ref"]):
            raise StateStoreError("Prepared node changed before native reduction.")
        result = validate_skill_result(result, skill_spec=spec, invocation=call)
        if {ref.sha256 for ref in output_refs} != set(result["output_artifact_sha256"]):
            raise StateStoreError("Native reduction outputs differ from its Skill result.")
        for ref in output_refs:
            if ref.kind == "research_artifact":
                view.read_object(ref)
            else:
                view.read_blob(ref)
        context = native_routing_context(view, staged_refs=tuple(
            ref for ref in output_refs if ref.kind == "research_artifact"))
        execution = {"skill_spec": spec, "skill_invocation": call, "skill_result": result,
                     "observation": build_observation(skill_spec=spec, invocation=call,
                         skill_result=result, created_at=result["created_at"])}
        return self.coordinator_for(context, call["capability_id"]).reduce_execution(context, execution)

    def coordinator_for(self, context, capability_id):
        return self.coordinators.owner(capability_id)

    def policy_obligations(self, prepared):
        from .research_autonomy import policy_obligation_projection
        return policy_obligation_projection(prepared.obligation_state)


    def reduce_turn(
        self,
        *,
        decision: Mapping[str, object] | None,
        failure: Mapping[str, object] | None,
        selected_action: Mapping[str, object] | None,
    ) -> KernelTurnReduction:
        if failure is not None:
            return KernelTurnReduction("policy_failure")
        if decision is None or selected_action is None:
            raise ArtifactValidationError("Research evidence turn lacks a decision.")
        route = {
            "pause": "pause",
            "plan_delta": "plan",
            "propose_finish": "finish",
            "execute_action": "execute",
        }.get(str(decision["decision_type"]))
        if route is None:
            raise ArtifactValidationError(
                "Research evidence decision route is invalid."
            )
        return KernelTurnReduction(route)


def native_kernel(view):
    """Choose rules from the frozen task target, never from a caller's preference."""
    if view.get('run_control', 'current') is not None:
        from .run_control import control_config
        if control_config(view)['target'] in {'proposal-prefix', 'exploratory-experiment'}:
            from .native_routing import native_routing_context
            from .proposal_kernel import ProposalAgentKernel
            return ProposalAgentKernel(native_routing_context(view))
    from .native_routing import native_routing_context
    return ResearchEvidenceAgentKernel(native_routing_context(view) if view.get('run_control', 'current') is not None else None)
