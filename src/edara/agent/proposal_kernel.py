"""Existing Proposal turn rules, bound to a fixed native view; no run factory."""
from __future__ import annotations
from typing import Mapping
from edara.errors import ArtifactValidationError
from .capability_routing import CapabilityActionDraft, CapabilityRoutingContext
from .kernel_types import PreparedAgentTurn
from .research_kernel import ResearchEvidenceAgentKernel
from .skill_contracts import canonical_sha256
from .proposal_capability_routing import (
    ProposalDesignCoordinator, active_nodes as _active_nodes,
    proposal_policy_obligations as _proposal_policy_obligations,
    REQUEST_EVIDENCE_PREFIX as _REQUEST_EVIDENCE_PREFIX,
    REOPEN_SEARCH_PREFIX as _REOPEN_SEARCH_PREFIX, NARROW_PREFIX as _NARROW_PREFIX,
    SWITCH_PREFIX as _SWITCH_PREFIX, ACQUIRE_PREFIX as _ACQUIRE_PREFIX,
    HARD_BLOCK_PREFIX as _HARD_BLOCK_PREFIX,
)
from .proposal_skills import (PROPOSAL_CAPABILITIES, EVIDENCE_BIND_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY, DESIGN_REVISE_CAPABILITY)

class ProposalAgentKernel(ResearchEvidenceAgentKernel):
    kernel_id = "proposal-design-agent-kernel-v2"

    def __init__(self, context: CapabilityRoutingContext):
        super().__init__(context)
        self.context = context
        self.proposal_coordinator = ProposalDesignCoordinator(context)

    def coordinator_for(self, context, capability_id):
        if capability_id in self.proposal_coordinator.capability_ids:
            return ProposalDesignCoordinator(context)
        return super().coordinator_for(context, capability_id)

    def policy_obligations(self, prepared):
        if 'schema_version' in prepared.obligation_state:
            return super().policy_obligations(prepared)
        return list(prepared.obligation_state['obligations'])

    def prepare_native_invocation(self, *, view, capability_id, plan_node_id):
        prepared = super().prepare_native_invocation(view=view,capability_id=capability_id,plan_node_id=plan_node_id)
        if capability_id in self.proposal_coordinator.capability_ids:
            from .native_routing import native_routing_context
            context = native_routing_context(view)
            node = next(n for n in context.plan['nodes'] if n['node_id'] == plan_node_id)
            if ProposalDesignCoordinator(context).scientific_rejection_exhausted(
                    context, node, inputs=prepared.inputs):
                raise ArtifactValidationError('Scientific review rejected these unchanged inputs three times.')
        from .research_evidence_skills import EVIDENCE_STATEMENT_CAPABILITY
        if capability_id == EVIDENCE_STATEMENT_CAPABILITY:
            from .native_proposal_state import proposal_gap_reference
            from .kernel_types import PreparedSkillInvocation
            gap = proposal_gap_reference(view,plan_node_id)
            return PreparedSkillInvocation(inputs={**prepared.inputs,
                'evidence_gap_sha256':prepared.inputs.get('evidence_gap_sha256','0'*64)
                if gap is None else gap.sha256})
        return prepared

    @staticmethod
    def _proposal_legal_id(body: Mapping[str, object]) -> str:
        priority = {
            HYPOTHESIS_SELECT_CAPABILITY: "0",
            DESIGN_REVIEW_CAPABILITY: "0",
            HYPOTHESIS_RIVAL_CAPABILITY: "1",
            DESIGN_REVISE_CAPABILITY: "2",
        }.get(str(body.get("capability_id")), "5")
        return f"legal-proposal-{priority}-{canonical_sha256(body)}"

    @staticmethod
    def _obligation_sha(plan: Mapping[str, object]) -> str:
        return canonical_sha256(
            {
                "plan_id": plan["plan_id"],
                "revision": plan["revision"],
                "obligations": _proposal_policy_obligations(plan),
            }
        )

    def prepare_turn(self, *, plan: Mapping[str, object], _skip_context_management: bool = False) -> PreparedAgentTurn:
        management = None if _skip_context_management else self.prepare_context_management_turn(plan)
        if management is not None:
            return management
        revision = self.prepare_revision_turn(plan)
        if revision is not None:
            return revision
        from .research_revision import supplementing
        if supplementing(self.context.store.view):
            return super().prepare_turn(plan=plan, _skip_context_management=True)
        self.proposal_coordinator._validate_context(self.context)
        if plan != self.context.plan:
            raise ArtifactValidationError("Proposal turn plan differs from its fixed view.")
        active = _active_nodes(plan)
        from .output_feedback import repair_choices
        repairs = repair_choices(self.context)
        review_choices = self.proposal_coordinator.joint_review_choices(self.context)
        materials = None
        repair_actions = []
        if repairs or review_choices:
            from .parameterized_planning import catalogue
            repair_actions, materials = catalogue([*repairs, *review_choices])
        proposal = [item for item in active
                    if item["capability_id"] in self.proposal_coordinator.capability_ids]
        if not proposal:
            return super().prepare_turn(plan=plan, _skip_context_management=True)
        drafts = list(
            self.proposal_coordinator.prepare_actions(
                self.context
            )
        )
        nodes = {str(item["node_id"]): item for item in plan["nodes"]}
        obligation_sha = self._obligation_sha(plan)
        if drafts and not repairs and all(
            draft.execution_mode in {"kernel_auto", "reviewer_gate"}
            for draft in drafts
        ):
            selected = drafts[0]
            action = selected.as_mapping()
            action["description"] = (
                "Execute one dependency-ready deterministic or independent-review "
                "Proposal obligation."
            )
            return PreparedAgentTurn(
                plan_node=dict(nodes[selected.plan_node_id]),
                legal_actions=(),
                auto_action=action,
                auto_rule_id=(
                    "proposal-reviewer-gate-ready-v1"
                    if selected.execution_mode == "reviewer_gate"
                    else "proposal-deterministic-obligation-ready-v1"
                ),
                obligation_state_sha256=obligation_sha,
                obligation_state={"obligations": _proposal_policy_obligations(plan)},
            )
        actions: list[dict[str, object]] = [
            {"action_id": self._proposal_legal_id(action), **action} for action in repair_actions
        ]
        for draft in drafts:
            action = draft.as_mapping()
            actions.append(
                {"action_id": self._proposal_legal_id(action), **action}
            )
        can_finish = not drafts and not review_choices and active and all(item["state"] == "verified" for item in active)
        from .research_revision import pending_requests
        can_finish = can_finish and not pending_requests(self.context.store.view)
        if can_finish:
            from .run_control import control_config
            if control_config(self.context.store.view)['target'] == 'proposal-prefix':
                from .native_proposal_state import derive_proposal_completion
                from .store_v2 import StateStoreError
                try:
                    derive_proposal_completion(self.context.store.view)
                except (ArtifactValidationError, StateStoreError):
                    can_finish = False
            else:
                from .research_cycle import can_finish_research
                can_finish = can_finish_research(self.context.store.view, plan=plan)
        if can_finish:
            selected = sorted(proposal, key=lambda item: str(item["node_id"]))[-1]
            finish = {
                "action_type": "propose_finish",
                "capability_id": "agent.completion.review",
                "plan_node_id": selected["node_id"],
                "description": "Verify the committed materials required by the task target.",
            }
            actions.append(
                {"action_id": self._proposal_legal_id(finish), **finish}
            )
        focus = (
            nodes[drafts[0].plan_node_id]
            if drafts
            else sorted(proposal, key=lambda item: str(item["node_id"]))[-1]
        )
        pause = {
            "action_type": "pause",
            "capability_id": "agent.control.pause",
            "plan_node_id": focus["node_id"],
            "description": (
                "Pause without choosing a Proposal evidence-gap recovery."
                if drafts
                and any(
                    draft.plan_node_id.startswith(
                        (
                            _REQUEST_EVIDENCE_PREFIX,
                            _REOPEN_SEARCH_PREFIX,
                            _NARROW_PREFIX,
                            _SWITCH_PREFIX,
                            _ACQUIRE_PREFIX,
                            _HARD_BLOCK_PREFIX,
                        )
                    )
                    for draft in drafts
                )
                else "Pause without executing a Proposal capability."
            ),
        }
        actions.append({"action_id": self._proposal_legal_id(pause), **pause})
        return PreparedAgentTurn(
            plan_node=dict(focus),
            legal_actions=tuple(actions),
            obligation_state_sha256=obligation_sha,
            obligation_state={"obligations": _proposal_policy_obligations(plan)},
            materials=materials,
        )
