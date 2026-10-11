"""Existing Proposal turn rules, bound to a fixed native view; no run factory."""
from __future__ import annotations
from typing import Mapping
from edara.errors import ArtifactValidationError
from .store_v2 import StateStoreError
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

    def prepare_native_invocation(self, *, view, capability_id, plan_node_id, skill_spec=None):
        prepared = super().prepare_native_invocation(view=view,capability_id=capability_id,
            plan_node_id=plan_node_id,skill_spec=skill_spec)
        if capability_id in self.proposal_coordinator.capability_ids:
            from .native_routing import native_routing_context
            context = native_routing_context(view)
            node = next(n for n in context.plan['nodes'] if n['node_id'] == plan_node_id)
            from .research_work_policy import effective, full_input
            if not (hasattr(view, 'state_ref') and full_input(effective(view))) and ProposalDesignCoordinator(context).scientific_rejection_exhausted(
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
        from .first_result_boundary import decision_turn
        boundary = decision_turn(self, plan)
        if boundary is not None:
            return boundary
        from .resource_selection import prepare_turn as prepare_resources
        resources=prepare_resources(self,plan)
        if resources is not None:return resources
        from .direction_feedback import prepare_direction_turn
        successor = prepare_direction_turn(self.context, plan)
        if successor is not None:
            return successor
        from .scientific_feasibility import prepare_turn as prepare_science
        scientific=prepare_science(self,plan)
        if scientific is not None:
            return scientific
        from .preparation_selection import prepare_turn
        preparation=prepare_turn(self,plan)
        if preparation is not None:
            return preparation
        revision = self.prepare_revision_turn(plan)
        if revision is not None:
            return revision
        # A bounded request is a continuation of its discovery route.  A
        # ready request-bound query must therefore take precedence over an
        # active failed Proposal repair node; otherwise Proposal routing can
        # hide the query forever and the loop reports a false no-legal-action.
        from .task_control import research_request_for_node
        from .discovery_planning import CAPABILITIES as DISCOVERY_CAPABILITIES
        from .research_evidence_skills import TOPIC_FRAME_CAPABILITY
        request_nodes = []
        if self.context is not None and hasattr(self.context, "store"):
            discovery_capabilities = set(DISCOVERY_CAPABILITIES) | {TOPIC_FRAME_CAPABILITY}
            request_nodes = [
                node for node in plan["nodes"]
                if node.get("state") == "ready"
                and str(node.get("capability_id")) in discovery_capabilities
                and research_request_for_node(self.context.store.view, str(node["node_id"])) is not None
            ]
        if request_nodes:
            return super().prepare_turn(plan=plan, _skip_context_management=True)
        from .research_revision import supplementing
        if supplementing(self.context.store.view):
            return super().prepare_turn(plan=plan, _skip_context_management=True)
        self.proposal_coordinator._validate_context(self.context)
        if plan != self.context.plan:
            raise ArtifactValidationError("Proposal turn plan differs from its fixed view.")
        active = _active_nodes(plan)
        from .output_feedback import repair_choices
        repairs = repair_choices(self.context)
        adjudication = self.proposal_coordinator.adjudication_choice(self.context)
        review_choices = [] if adjudication is not None else self.proposal_coordinator.joint_review_choices(self.context)
        request_choices = [] if adjudication is not None else self.proposal_coordinator.research_request_choices(self.context)
        cycle_actions = [action for action in review_choices if action.get('cycle_action')]
        review_choices = [action for action in review_choices if not action.get('cycle_action')]
        materials = None
        repair_actions = []
        if repairs or review_choices:
            from .parameterized_planning import catalogue
            repair_actions, materials = catalogue([*repairs, *review_choices])
        proposal = [item for item in active
                    if item["capability_id"] in self.proposal_coordinator.capability_ids]
        if not proposal and self._cycle_review() is not None:
            completed = [
                item for item in plan["nodes"]
                if item["capability_id"] in self.proposal_coordinator.capability_ids
                and item["state"] == "verified"
            ]
            if completed:
                proposal = [sorted(completed, key=lambda item: str(item["node_id"]))[-1]]
        if not proposal:
            return super().prepare_turn(plan=plan, _skip_context_management=True)
        drafts = list(
            self.proposal_coordinator.prepare_actions(
                self.context
            )
        )
        nodes = {str(item["node_id"]): item for item in plan["nodes"]}
        obligation_sha = self._obligation_sha(plan)
        if adjudication is not None and not repairs:
            action = dict(adjudication)
            focus = nodes[str(action["plan_node_id"])]
            pause = {
                "action_type": "pause",
                "capability_id": "agent.control.pause",
                "plan_node_id": focus["node_id"],
                "description": "Pause without deciding the finite Proposal review.",
            }
            actions = [
                {"action_id": self._proposal_legal_id(action), **action},
                {"action_id": self._proposal_legal_id(pause), **pause},
            ]
            from .task_control import diagnose_actions
            return PreparedAgentTurn(
                plan_node=dict(focus),
                legal_actions=tuple(actions),
                obligation_state_sha256=obligation_sha,
                obligation_state={"obligations": _proposal_policy_obligations(plan)},
                diagnostics=diagnose_actions(actions, route_exhausted=True),
            )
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
        actions.extend(
            {"action_id": self._proposal_legal_id(action), **action}
            for action in request_choices
        )
        for draft in drafts:
            action = draft.as_mapping()
            actions.append(
                {"action_id": self._proposal_legal_id(action), **action}
            )
        actions.extend(
            {"action_id": self._proposal_legal_id(action), **action}
            for action in cycle_actions
        )
        if adjudication is not None and not drafts and not repairs:
            actions.append({"action_id": self._proposal_legal_id(adjudication), **adjudication})
        from .condition_aware_proposal import effective as condition_mode
        reviewed_delivery = condition_mode(self.context.store.view) is not None
        can_finish = (not drafts and not review_choices and (not request_choices or reviewed_delivery)
                      and active and all(item["state"] == "verified" for item in active))
        from .research_revision import pending_requests
        can_finish = can_finish and not pending_requests(self.context.store.view)
        if can_finish:
            from .run_control import control_config
            if control_config(self.context.store.view)['target'] == 'proposal-prefix':
                from .native_proposal_state import derive_proposal_completion, target_completion
                try:
                    (target_completion if reviewed_delivery else derive_proposal_completion)(self.context.store.view)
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
            cycle_review = self._cycle_review()
            if cycle_review is not None:
                finish.update(
                    cycle_action="stop",
                    next_objective=None,
                    cycle_reason="The valid result answers the current task or supports a bounded final report.",
                    cycle_parent_result_review_sha256=cycle_review["review_sha256"],
                    cycle_preserved_prefix=[cycle_review["review_sha256"]],
                    cycle_invalidated_suffix=[],
                    cycle_completion_conditions=[
                        "Report the valid result, its limitations and unresolved questions.",
                    ],
                )
            actions.append(
                {"action_id": self._proposal_legal_id(finish), **finish}
            )
        direction_actions = []
        cycle_review = self._cycle_review()
        if (cycle_review is not None and not drafts and not review_choices
                and hasattr(self.context.store, "view")):
            from .task_control import control_action, direction_control_options
            direction_actions = direction_control_options(
                self.context.store.view, plan_node_id=sorted(proposal, key=lambda item: str(item["node_id"]))[-1]["node_id"],
                route_exhausted=True)
            for action in direction_actions:
                if cycle_review is not None:
                    kind = action["control_kind"]
                    if kind in {"close_direction", "switch_direction"}:
                        action = {
                            **action,
                            "cycle_action": kind,
                            "next_objective": "Select a replacement research direction under the same task objective.",
                            "cycle_reason": "The valid result changes whether the current direction remains worth pursuing.",
                            "cycle_parent_result_review_sha256": cycle_review["review_sha256"],
                            "cycle_preserved_prefix": [cycle_review["review_sha256"]],
                            "cycle_invalidated_suffix": [],
                            "cycle_completion_conditions": [
                                "A successor plan is bound to the selected active direction.",
                            ],
                        }
                    elif kind == "finish_exploration":
                        review = cycle_review["review"]
                        preserved = []
                        for sha in (
                            cycle_review["review_sha256"],
                            review["primary_execution_sha256"],
                            review["execution_card_sha256"],
                            review["collection_sha256"],
                        ):
                            ref = self.context.store.view.reference("research_artifacts", sha)
                            if ref is not None:
                                preserved.append(ref.as_dict())
                        summary = "; ".join(review["conclusions"]) or (
                            "The valid result supports an explicit task-level stop."
                        )
                        action = control_action(
                            control_kind=kind,
                            plan_node_id=action["plan_node_id"],
                            description=action["description"],
                            outcome="valid_result_reported",
                            reason_code="research_cycle_stop",
                            summary=summary,
                            limitations=review["limitations"],
                            preserved_refs=preserved,
                            cycle_action="stop",
                            next_objective=None,
                            cycle_reason="The valid result is sufficient for a task-level report without a paper.",
                            cycle_parent_result_review_sha256=cycle_review["review_sha256"],
                        )
                if self.context is not None:
                    from .experiment_commitment import enabled
                    if enabled(self.context.store.view):
                        from .direction_feedback import SCHEMA as assessment_schema
                        action['direction_assessment_schema'] = assessment_schema
                actions.append({"action_id": self._proposal_legal_id(action), **action})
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
        from .task_control import diagnose_actions
        excluded_candidates = []
        offered_nodes = {str(action.get("plan_node_id")) for action in actions}
        for item in proposal:
            node_id = str(item["node_id"])
            if node_id in offered_nodes:
                continue
            state = str(item.get("state", ""))
            reason = "duplicate_or_exhausted" if state in {"verified", "failed", "rejected"} else (
                "waiting_subtask" if state in {"running", "pending"} else "route_not_covered"
            )
            excluded_candidates.append({"action_id": f"proposal-node-{node_id}", "excluded_reason": reason})
        return PreparedAgentTurn(
            plan_node=dict(focus),
            legal_actions=tuple(actions),
            obligation_state_sha256=obligation_sha,
            obligation_state={"obligations": _proposal_policy_obligations(plan)},
            materials=materials,
            diagnostics=diagnose_actions(actions, excluded=excluded_candidates,
                                         route_exhausted=bool(direction_actions)),
        )

    def _cycle_review(self):
        from .research_cycle import committed_result_review
        view = self.context.store.view
        if not hasattr(view, "references"):
            return None
        context = committed_result_review(view)
        if context is None or context["review"]["scientifically_valid"] is not True:
            return None
        if any(
            view.read_object(ref)["parent_result_review_sha256"]
            == context["review_sha256"]
            for _, ref in view.references("research_cycles")
        ):
            return None
        return context
