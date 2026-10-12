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
from .store_v2 import ObjectRef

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

    def prepare_turn(self, *, plan: Mapping[str, object], _skip_context_management: bool = False) -> PreparedAgentTurn:
        management = None if _skip_context_management else self.prepare_context_management_turn(plan)
        if management is not None:
            return management
        from .direction_feedback import prepare_direction_turn
        successor = prepare_direction_turn(self.context, plan)
        if successor is not None:
            return successor
        revision = self.prepare_revision_turn(plan)
        if revision is not None:
            return revision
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
            from .research_revision import supplementing
            human_supplement = supplementing(self.context.store.view)
            selected_material_node = any(
                n['state'] == 'ready' and n['node_id'].startswith(
                    ('node-repair-', 'node-evidence-supplement-')
                ) for n in plan['nodes']
            )
            from .policy_evidence_need import feedback as evidence_returns
            returned_to_proposal = bool(evidence_returns(self.context.store.view)) and not any(
                n['capability_id'].startswith('proposal.') and n['state'] not in {'invalidated','superseded'}
                for n in plan['nodes'])
            completed_admission = (self._evidence_admission(plan)
                                   if self._completed_admission_enabled() else None)
            if active_discovery(plan) or active_atomization(plan, source=self.context.store) or supplement or human_supplement or repairs or designs or selected_material_node or returned_to_proposal or completed_admission is not None:
                if human_supplement:
                    from .discovery_planning import proposal_recovery_nodes, selected_node
                    from .research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
                    recovery = proposal_recovery_nodes(plan)
                    covered = any(n['node_id'] in recovery and n['capability_id'] == EVIDENCE_COVERAGE_CAPABILITY
                                  and n['state'] == 'verified' for n in plan['nodes'])
                    if active_discovery(plan):
                        drafts = choices(self.context)
                    elif covered:
                        drafts = evidence_choices(self.context) if supplement else []
                    else:
                        from .policy_evidence_need import reading_choices
                        drafts = reading_choices(self.context, atom_choices(self.context, supplement=True), recovery)
                else:
                    drafts = (evidence_choices(self.context) if supplement else
                          atom_choices(self.context) if active_atomization(plan, source=self.context.store) else choices(self.context))
                drafts += repairs
                drafts += designs
                admission = completed_admission or self._evidence_admission(plan)
                if admission is not None and supplement:
                    from .evidence_planning import supplementation_exhausted
                    if supplementation_exhausted(self.context):
                        drafts = []
                        admission['description'] += (
                            ' The deterministic supplementation limit has been reached for this unresolved gap. '
                            'Carry the recorded open questions into Proposal; do not claim the missing relation is established.')
                if drafts or admission is not None:
                    from .parameterized_planning import catalogue
                    drafts, materials = catalogue(drafts)
                    actions = [{'action_id': a['capability_id'], **a} for a in drafts]
                    if admission is not None:
                        actions.append(admission)
                    focus = sorted(plan['nodes'], key=lambda n: n['node_id'])[0]
                    pause = dict(action_type='pause', capability_id='agent.control.pause',
                                 plan_node_id=focus['node_id'], description='Pause with the current discovery diagnosis.')
                    actions.append({'action_id': pause['capability_id'], **pause})
                    obligations = derive_research_obligation_state(plan)
                    return PreparedAgentTurn(plan_node=focus, legal_actions=tuple(actions),
                        obligation_state_sha256=obligation_state_sha256(obligations), obligation_state=obligations, materials=materials)
                ready = [n for n in plan['nodes'] if n['state'] == 'ready']
                if len(ready) == 1 and ready[0]['node_id'].startswith(
                        ('node-discovery-', 'node-atomization-', 'node-repair-', 'node-evidence-supplement-', 'node-human-supplement-', 'node-policy-supplement-')):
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
            and self._completion_materials_ready(plan)
        ):
            selected = sorted(active, key=lambda item: str(item["node_id"]))[-1]
            primary = {
                "action_type": "propose_finish",
                "capability_id": "agent.completion.review",
                "plan_node_id": selected["node_id"],
                "description": "Request independent verification of the Stage 0--2 evidence prefix.",
            }
        from .preparation_authority import capabilities as effective_capabilities
        excluded_candidates: list[dict[str, object]] = []
        ready_ids = {draft.plan_node_id for draft in action_drafts}
        owned = set()
        for coordinator in self.coordinators.coordinators:
            owned.update(coordinator.capability_ids)
        for node in plan["nodes"]:
            state = node["state"]
            capability = str(node["capability_id"])
            if state == "ready" and node["node_id"] not in ready_ids:
                reason = ("not_authorized" if self.context is not None and self.context.task_root
                          and capability not in effective_capabilities(self.context.store.view)
                          else "capability_not_assembled" if capability not in owned
                          else "duplicate_or_exhausted")
                excluded_candidates.append({"candidate_id": node["node_id"], "excluded_reason": reason})
            elif state in {"pending", "running"}:
                excluded_candidates.append({"candidate_id": node["node_id"], "excluded_reason": "waiting_subtask"})
            elif state == "blocked":
                excluded_candidates.append({"candidate_id": node["node_id"], "excluded_reason": "missing_input"})
        route_exhausted = not action_drafts and not any(
            node["state"] in {"pending", "running"} for node in plan["nodes"]
        )
        direction_actions: list[dict[str, object]] = []
        if primary is None and not action_drafts and self.context is not None and hasattr(self.context.store, "view"):
            from .task_control import direction_control_options
            direction_actions = direction_control_options(
                self.context.store.view, plan_node_id=sorted(nodes)[0], route_exhausted=route_exhausted)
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
        elif direction_actions:
            actions.extend({"action_id": self._legal_id(action), **action} for action in direction_actions)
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
        from .task_control import diagnose_actions
        return PreparedAgentTurn(
            plan_node=dict(nodes[str(focus["plan_node_id"])]),
            legal_actions=tuple(actions),
            obligation_state_sha256=obligation_sha,
            obligation_state=obligation_state,
            materials=() if bound_topic else None,
            diagnostics=diagnose_actions(actions, excluded=excluded_candidates,
                                         route_exhausted=route_exhausted),
        )

    def prepare_context_management_turn(self, plan: Mapping[str, object]) -> PreparedAgentTurn | None:
        """Offer executable management work while the original turn is suspended."""
        if self.context is None or self.context.store is None:
            return None
        view = self.context.store.view
        if not hasattr(view, "references"):
            return None
        from .context_management import pending_plans, management_routes
        choices = pending_plans(view)
        if not choices:
            return None
        if len(choices) != 1:
            from .store_v2 import StateStoreError
            raise StateStoreError('Only one scientific invocation may be suspended.')
        _, plan_ref, management = choices[0]
        prepared = view.read_object(ObjectRef.parse(management["prepared_ref"]))
        invocation = prepared["invocation"]
        node_id = invocation["plan_node_id"]
        node = next((item for item in plan["nodes"] if item["node_id"] == node_id), None)
        if node is None:
            raise ArtifactValidationError('Suspended invocation has no plan node.')
        routes = management_routes(view, plan_ref, management)
        actions = []
        for route in routes or (None,):
            action = {"action_type": "context_management" if route else "pause",
                  "capability_id": route or "agent.control.pause", "plan_node_id": node_id,
                  "description": ("Regenerate a complete compact object from the original inputs; preserve the truncated response and its cost."
                                  if route == 'context.output_compact' else
                                  "Reencode the complete regeneration request losslessly using its already authorized encoding; preserve sources, limits and prior calls."
                                  if route == 'context.reencode' else
                                  "Split only the next unfinished source-bound list partition; preserve the original research goal and completed work."
                                  if route == 'context.split' else
                                  "Execute the next frozen list partition with all shared constraints; retain its actual response and receipt."
                                  if route == 'context.continue_batch' else
                                  "Regenerate only this unfinished partition as compact complete JSON; preserve its identities and required fields."
                                  if route == 'context.list_compact' else
                                  "Retain this complete source passage after rejected summaries; continue other batches and check the final input budget."
                                  if route == 'context.retain_source' else
                                  "Reuse an independently reviewed excerpt of the exact same source and model configuration without a new call."
                                  if route == 'context.reuse' else
                                  "Process the next source-bound summary batch; resume the suspended request after complete coverage."
                                  if route else "No safe context-management route remains for the frozen input.")}
            actions.append({"action_id": self._legal_id(action), **action})
        obligations = derive_research_obligation_state(plan)
        diagnostics = None
        if management['implementation'] in {'context-manager/v5', 'context-manager/v6'}:
            from .context_helper_v4 import admission
            detail = admission(view, plan_ref, management)
            diagnostics = dict(context_admission={key: value for key, value in detail.items() if key != 'selection'},
                               context_plan_ref=plan_ref.as_dict())
        from .context_management import mechanical_action
        automatic = mechanical_action(view, management, actions)
        from .context_reencoding_action import RULE as REENCODE_RULE
        return PreparedAgentTurn(plan_node=dict(node), legal_actions=tuple(actions),
                                 auto_action=automatic,
                                 auto_rule_id=(REENCODE_RULE if automatic['capability_id'] == 'context.reencode'
                                               else 'unique-context-list-action/v1') if automatic is not None else None,
                                 obligation_state_sha256=obligation_state_sha256(obligations),
                                 obligation_state=obligations, materials=(), diagnostics=diagnostics)

    def _completion_materials_ready(self, plan):
        from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
        if self.context is None:
            verified = {n['capability_id'] for n in plan['nodes'] if n['state'] == 'verified'}
            return {EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY} <= verified
        from .runtime import package_sources
        # Keep menus captured by older implementations reproducible during replay.
        if (self.context.store.source_manifest.get('package_sources', {}).get('agent/run_control.py')
                not in {package_sources()['agent/run_control.py'],
                        '38642d6b438a527aa456fef5f30eb19d428338195f29d9ad91d1495c4d85d4bd',
                        'cf379ed480e9975c99726d299ce32ea667cdee457adfe2da34d6207ff02fa957'}):
            return True
        from .run_control import completion_materials, CompletionMaterialsUnavailable
        try:
            completion_materials(self.context.store.view)
        except CompletionMaterialsUnavailable:
            return False
        return True

    def _completed_admission_enabled(self):
        # Historical Policy menus are reconstructed with their frozen source
        # identity. Only the new consumer exposes the completed frontier.
        manifest = getattr(self.context.store, 'source_manifest', None)
        if manifest is None or 'package_sources' not in manifest:
            return True
        from .runtime import package_sources
        return (manifest['package_sources'].get('agent/research_kernel.py')
                == package_sources()['agent/research_kernel.py'])

    def _scoped_evidence_admission(self):
        manifest = getattr(self.context.store, 'source_manifest', None)
        if manifest is None or 'package_sources' not in manifest:
            return True
        from .runtime import package_sources
        # Saved Policy menus retain their original admission semantics.
        return (manifest['package_sources'].get('agent/research_kernel.py')
                in {package_sources()['agent/research_kernel.py'],
                    'f4aefe50ca0e7e1383893d0b491e736ede19beaee2b872c73f7229c6616b4e20',
                    '79e2525b28c146a820cd64cc1bab9fc445c6237306620e2cb961b7e8490858d9',
                    '8151e1f912b0c73fbc361b3fee933eb9034f62fe3dc644bdfadfaddb64e804a0'})

    def _prioritized_revision_enabled(self):
        from .resume_state import continuation_enabled
        if continuation_enabled(self.context.store.view):
            return True
        manifest = getattr(self.context.store, 'source_manifest', None)
        if manifest is None or 'package_sources' not in manifest:
            return True
        from .runtime import package_sources
        return (manifest['package_sources'].get('agent/research_kernel.py')
                in {package_sources().get('agent/research_kernel.py', 'unavailable'),
                    'f4aefe50ca0e7e1383893d0b491e736ede19beaee2b872c73f7229c6616b4e20',
                    '79e2525b28c146a820cd64cc1bab9fc445c6237306620e2cb961b7e8490858d9'})

    def _admission_coverage(self, plan, completion):
        """Bind the selected coverage to the current focus and evidence plan."""
        from .execution_state import read_skill_execution
        from .research_capability_routing import execution_history
        from .research_evidence_skills import ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY
        view = self.context.store.view
        nodes = {n['node_id']: n for n in plan['nodes']}
        current = {}
        for execution in execution_history(self.context.store):
            call, result = execution['skill_invocation'], execution['skill_result']
            if (result['status'] == 'completed'
                    and nodes[call['plan_node_id']]['state'] == 'verified'
                    and call['capability_id'] in {ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY}):
                current[call['capability_id']] = result['outputs']
        if not {ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY} <= current.keys():
            return None
        graph_ref, coverage_ref = completion['graph_ref'], completion['coverage_ref']
        graph = view.read_object(ObjectRef.parse(graph_ref))
        if graph['focus_portfolio_sha256'] != current[ATOM_FOCUS_CAPABILITY]['focus_portfolio_sha256']:
            return None
        attempts = [view.read_object(ref) for _, ref in view.references('action_attempts')]
        attempts = [a for a in attempts if coverage_ref in a['output_artifacts']
                    and nodes[a['plan_node_id']]['state'] in {'verified', 'invalidated'}]
        if not attempts:
            return None
        attempt = max(attempts, key=lambda a: a['source_state_ref']['sequence'])
        execution = read_skill_execution(view, ObjectRef.parse(attempt['source_execution']))
        inputs = execution['skill_invocation']['inputs']
        if (execution['skill_result']['status'] != 'completed'
                or inputs.get('evidence_graph_sha256') != graph_ref['sha256']
                or inputs.get('evidence_plan_sha256') != current[EVIDENCE_QUERY_CAPABILITY]['evidence_plan_sha256']):
            return None
        return attempt

    def _evidence_admission(self, plan):
        if self.context is None or any(n['state'] in {'ready', 'pending'} for n in plan['nodes']):
            return None
        if any(n['capability_id'].startswith('proposal.')
               and n['state'] not in {'invalidated', 'superseded'} for n in plan['nodes']):
            return None
        from .discovery_planning import proposal_recovery_nodes
        from .research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY, EVIDENCE_GRAPH_CAPABILITY
        from .run_control import control_config, derive_completion
        from .store_v2 import StateStoreError
        scoped = self._scoped_evidence_admission()
        completion = None
        if scoped:
            try:
                completion = derive_completion(self.context.store.view)
                coverage_attempt = self._admission_coverage(plan, completion)
            except (StateStoreError, ArtifactValidationError):
                return None
            if coverage_attempt is None:
                return None
        recovery = proposal_recovery_nodes(plan)
        covered = any(n['node_id'] in recovery and n['capability_id'] == EVIDENCE_COVERAGE_CAPABILITY
                      and n['state'] == 'verified' for n in plan['nodes'])
        if recovery and not covered:
            if self.context is None or not hasattr(self.context, 'store'):
                return None
            # Explicit human supplementation must consume its new materials;
            # it cannot admit an older coverage artifact.
            if any(n['node_id'].startswith('node-human-supplement-') for n in plan['nodes']
                   if n['node_id'] in recovery):
                return None
            from .evidence_planning import supplementation_exhausted
            inspected_gap = any(n['node_id'] in recovery and n['capability_id'] == EVIDENCE_COVERAGE_CAPABILITY
                                and n['state'] == 'invalidated' for n in plan['nodes'])
            if scoped:
                nodes = {n['node_id']: n for n in plan['nodes']}
                coverage_node = nodes[coverage_attempt['plan_node_id']]
                inspected_gap = (
                    coverage_node['state'] == 'invalidated'
                    and coverage_attempt['result']['state'] == 'rejected'
                    and coverage_attempt['result']['reason_code'] == 'evidence_coverage_gap_requires_plan_revision'
                    and any(parent in recovery and nodes[parent]['capability_id'] == EVIDENCE_GRAPH_CAPABILITY
                            for parent in coverage_node['dependencies']))
            if not inspected_gap and not supplementation_exhausted(self.context):
                return None
        if control_config(self.context.store.view)['target'] == 'evidence-prefix':
            return None
        if completion is None:
            try:
                completion = derive_completion(self.context.store.view)
            except (StateStoreError, ArtifactValidationError):
                return None
        if completion['verdict']['status'] not in {'accepted', 'accepted_with_open_questions'}:
            return None
        return dict(action_id='agent.proposal.admit', action_type='propose_finish',
            capability_id='agent.completion.review', plan_node_id=sorted(plan['nodes'], key=lambda n: n['node_id'])[-1]['node_id'],
            description='Enter Proposal with the current independently reviewed evidence. '
                'Provide research_intent stating the evidence basis in evidence_goals, the bounded question, '
                'and remaining gaps in uncertainties. This admits design work; joint review still decides scientific validity.')


    def prepare_revision_turn(self, plan):
        if self.context is None:
            return None
        from .research_revision import choices, supplementing
        if supplementing(self.context.store.view):
            return None
        from .parameterized_planning import catalogue
        from .preparation_planning import node_blockers
        ready = [n for n in plan['nodes'] if n['state'] == 'ready' and n['node_id'].startswith(('node-revision-', 'node-continuation-'))
                 and not node_blockers(self.context, n)]
        obligations = derive_research_obligation_state(plan)
        if ready:
            node = ready[0]
            return PreparedAgentTurn(plan_node=node, legal_actions=(),
                auto_action=dict(action_type='execute_skill', capability_id=node['capability_id'],
                    plan_node_id=node['node_id'], description='Execute the revision selected by Policy.'),
                auto_rule_id='policy-selected-revision-v1',
                obligation_state=obligations, obligation_state_sha256=obligation_state_sha256(obligations))
        from .research_revision import prioritized_request, feedback_request
        priority = prioritized_request(self.context, plan) if self._prioritized_revision_enabled() else None
        if priority is not None:
            repairs = [n for n in plan['nodes'] if n['state'] == 'ready'
                       and n['node_id'] in priority['repair_nodes'] and not node_blockers(self.context, n)]
            if repairs:
                node = repairs[0]
                return PreparedAgentTurn(plan_node=node, legal_actions=(),
                    auto_action=dict(action_type='execute_skill', capability_id=node['capability_id'],
                        plan_node_id=node['node_id'], description='Execute the repair already selected for this revision.'),
                    auto_rule_id='policy-selected-revision-repair-v1',
                    obligation_state=obligations, obligation_state_sha256=obligation_state_sha256(obligations))
        from .continuation_candidates import collect
        drafts = collect(self.context, parent_ref=None if priority is None else self.context.store.view.reference(
            'revision_requests', priority['request']['request_id']).as_dict())
        if priority is not None:
            from .output_feedback import repair_choices
            from .atomization_planning import selected_materials
            for option in repair_choices(self.context):
                feedback_id = selected_materials(option)[0].removeprefix('repair:')
                owner = feedback_request(self.context.store.view, feedback_id)
                parent_ref = self.context.store.view.reference(
                    'revision_requests', priority['request']['request_id']).as_dict()
                if owner is not None and (owner['request_id'] == priority['request']['request_id']
                        or owner.get('parent_ref') == parent_ref):
                    drafts.append(option)
        if not drafts and priority is None:
            return None
        if priority is None and any(n['state'] in {'pending', 'ready'} and not node_blockers(self.context, n) for n in plan['nodes']):
            return None
        # The human request is a material, not an instruction to bypass Policy.
        from .evidence_planning import choices as evidence_choices, active_supplementation
        from .research_revision import pending_requests
        bounded_return=any('consumer' in request and (self.context.store.view.get(
            'revision_supplement_returns',request['request_id']) or {}).get('status') in {'no_material','failed'}
            for request in pending_requests(self.context.store.view))
        if priority is None and active_supplementation(self.context) and not bounded_return:
            drafts += evidence_choices(self.context)
        actions, materials = catalogue(drafts)
        focus = plan['nodes'][0]
        if not any(action['action_type']=='pause' for action in actions):
            actions.append(dict(action_type='pause', capability_id='agent.control.pause',
                plan_node_id=focus['node_id'], description='Pause to resolve the revision scope.'))
        return PreparedAgentTurn(plan_node=focus,
            legal_actions=tuple(dict(action_id=self._legal_id(a), **a) for a in actions),
            materials=materials, obligation_state=obligations,
            obligation_state_sha256=obligation_state_sha256(obligations))

    def prepare_native_invocation(self, *, view, capability_id: str, plan_node_id: str,
                                  skill_spec=None) -> PreparedSkillInvocation:
        from .native_routing import native_routing_context
        # Auditing a preparation replays its persisted contract, not the
        # current registry. Live preparation omits this argument.
        relation_version = None
        analysis_version = None
        if skill_spec is not None:
            from .skill_contracts import validate_skill_spec
            spec = validate_skill_spec(skill_spec)
            if spec["capability_id"] != capability_id:
                raise ArtifactValidationError("Prepared Skill capability differs from its coordinator.")
            if capability_id in {'analysis.primary.generate', 'analysis.independent.generate'}:
                analysis_version = spec['skill_version']
                if analysis_version not in {'v1','v2','v3'}:
                    raise ArtifactValidationError('Analysis generation Skill version is unsupported.')
            if capability_id == "evidence.relation.review":
                relation_version = spec["skill_version"]
                if relation_version not in {"v2", "v3", "v4", "v5"}:
                    raise ArtifactValidationError("Evidence relation Skill version is unsupported.")

        def bound(inputs):
            values = dict(inputs)
            from .task_control import research_request_for_node
            request = research_request_for_node(view, plan_node_id)
            if request is not None:
                request_sha = request["request_sha256"]
                prior = values.get("research_request_sha256")
                if prior is not None and prior != request_sha:
                    raise ArtifactValidationError("Skill inputs bind another research request.")
                values["research_request_sha256"] = request_sha
            from .preparation_planning import admit
            admit(view, capability_id, values)
            return values

        context = native_routing_context(view)
        ready = [node for node in context.plan["nodes"] if node["node_id"] == plan_node_id
                 and node["capability_id"] == capability_id and node["state"] == "ready"]
        if len(ready) != 1:
            raise ArtifactValidationError("Native research invocation is not the focused ready node.")
        from .work_successor import inputs as successor_inputs
        continued = successor_inputs(view, ready[0])
        if continued is not None:
            return PreparedSkillInvocation(inputs=bound(continued))
        revision = view.get('revision_selections', plan_node_id)
        if revision is not None and revision['purpose'] == 'revise':
            from .store_v2 import ObjectRef
            request = view.get('revision_requests', revision['request_id'])
            from .execution_state import read_skill_execution
            original = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
            from .research_revision import REVIEW_CONSUMER_SCHEMA
            consumer=request.get('consumer',{})
            consumer_capability=(consumer['capability_id'] if consumer.get('schema_version')=='edara.preparation-author-consumer/v1'
                else 'proposal.design.review' if consumer.get('schema_version')==REVIEW_CONSUMER_SCHEMA else original['capability_id'])
            if consumer_capability != capability_id:
                raise ArtifactValidationError('Revision capability differs from its explicit consumer.')
            nodes = {n['node_id']: n for n in context.plan['nodes']}
            if any(nodes[key]['state'] != 'verified' for key in ready[0]['dependencies']):
                raise ArtifactValidationError('Revision inputs changed after selection; select current materials again.')
            from .research_revision import consumer_inputs
            return PreparedSkillInvocation(inputs=bound(consumer_inputs(view, request, ready[0])))
        request = view.get('repair_requests', plan_node_id)
        if request is not None:
            from .store_v2 import ObjectRef
            feedback = view.get('output_feedback', request['feedback_id'])
            from .output_feedback import feedback_applicable
            if not feedback_applicable(view, feedback, selected_repair_node=plan_node_id):
                request = None
            else:
                original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
                if original['capability_id'] != capability_id:
                    raise ArtifactValidationError('Repair capability differs from its original attempt.')
                return PreparedSkillInvocation(inputs=bound(original['inputs']))
        from .resource_discovery import CAPABILITIES as RESOURCE_CAPABILITIES
        if capability_id in RESOURCE_CAPABILITIES:
            from .resource_selection import inputs
            return PreparedSkillInvocation(inputs=bound(inputs(view,ready[0])))
        from .scientific_feasibility import CAPABILITIES as SCIENCE_CAPABILITIES
        if capability_id in SCIENCE_CAPABILITIES:
            from .scientific_feasibility import inputs as scientific_inputs
            return PreparedSkillInvocation(inputs=bound(scientific_inputs(view,ready[0])))
        from .preparation_authority import CAPABILITIES as PREPARATION_CAPABILITIES
        if capability_id in PREPARATION_CAPABILITIES:
            from .preparation_selection import inputs
            return PreparedSkillInvocation(inputs=bound(inputs(view,ready[0])))
        owner = self.coordinator_for(context, capability_id)
        options = {"relation_version": relation_version} if capability_id == "evidence.relation.review" else {}
        if capability_id in {'analysis.primary.generate','analysis.independent.generate'}:
            options['analysis_version'] = analysis_version
        return PreparedSkillInvocation(inputs=bound(owner.prepare_invocation(context, ready[0], **options)))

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
        from .resource_discovery import CAPABILITIES as RESOURCE_CAPABILITIES
        if capability_id in RESOURCE_CAPABILITIES:
            from .resource_selection import Coordinator
            return Coordinator()
        from .scientific_feasibility import CAPABILITIES as SCIENCE_CAPABILITIES
        if capability_id in SCIENCE_CAPABILITIES:
            from .scientific_feasibility import Coordinator
            return Coordinator()
        from .preparation_authority import CAPABILITIES
        if capability_id in CAPABILITIES:
            from .preparation_selection import PreparationCoordinator
            return PreparationCoordinator()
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
        if control_config(view)['target']=='resource-preparation':
            from .native_routing import native_routing_context
            return ResourcePreparationKernel(native_routing_context(view))
        if control_config(view)['target'] in {'proposal-prefix', 'exploratory-experiment'}:
            from .native_routing import native_routing_context
            from .proposal_kernel import ProposalAgentKernel
            return ProposalAgentKernel(native_routing_context(view))
    from .native_routing import native_routing_context
    return ResearchEvidenceAgentKernel(native_routing_context(view) if view.get('run_control', 'current') is not None else None)


class ResourcePreparationKernel(ResearchEvidenceAgentKernel):
    kernel_id='resource-preparation-kernel-v1'
    def prepare_turn(self,*,plan,_skip_context_management=False):
        management = None if _skip_context_management else self.prepare_context_management_turn(plan)
        if management is not None:
            return management
        from .preparation_selection import prepare_turn as prepare
        from .resource_selection import prepare_turn as discover
        prepared=prepare(self,plan)
        return prepared if prepared is not None else discover(self,plan,standalone=True)
