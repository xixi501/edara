"""Material-bound control routing for the API research mainline."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError
from .capability_routing import CapabilityActionDraft, CapabilityReduction, CapabilityRoutingContext
from .contracts import canonical_json_bytes
from .skill_contracts import canonical_sha256
from .proposal_contracts import (ZERO_SHA256, validate_hypothesis_candidate,
    validate_hypothesis_set, validate_method_design, validate_experiment_plan,
    validate_proposal_evidence_view, validate_proposal_issue_ledger, validate_proposal_revision)
from .proposal_skills import (DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    EVIDENCE_BIND_CAPABILITY, EXECUTION_CARD_CAPABILITY, EXPERIMENT_DESIGN_CAPABILITY,
    HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY,
    METHOD_DESIGN_CAPABILITY, PACKAGE_PROJECT_CAPABILITY, PROBLEM_ANCHOR_CAPABILITY)
from .subject_api_skills import CAPABILITY as SUBJECT_API_CAPABILITY
from .api_analysis_skills import (ANALYSIS_CAPABILITIES, BASE, PRIMARY_GENERATE,
    PRIMARY_REVIEW, PRIMARY_RUN, INDEPENDENT_GENERATE, INDEPENDENT_REVIEW,
    INDEPENDENT_RUN, VERIFY, RESULT_REVIEW)
from .paper_skills import (PAPER_CAPABILITIES, PAPER_COMPOSE_CAPABILITY,
    PAPER_REVIEW_CAPABILITY, PAPER_EXPORT_CAPABILITY)
from .research_capability_routing import EVIDENCE_STATEMENT_CAPABILITY, execution_history, research_node
from .research_evidence_contracts import (build_evidence_gap, validate_evidence_graph,
    validate_evidence_relation, validate_evidence_statement, validate_literature_query_plan_v2)
from .research_evidence_skills import (ATOM_FOCUS_CAPABILITY, EVIDENCE_GRAPH_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY, EVIDENCE_RELATION_CAPABILITY, PDF_PARSE_CAPABILITY,
    QUERY_PLAN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY, TOPIC_FRAME_CAPABILITY)
from .native_routing import NativeRoutingState
from .research_workspace_v2 import ResearchArtifactReadView
from .store_v2 import StateStoreError

REQUEST_EVIDENCE_PREFIX = "node-proposal-request-evidence-"
REOPEN_SEARCH_PREFIX = "node-proposal-reopen-search-"
NARROW_PREFIX = "node-proposal-narrow-"
SWITCH_PREFIX = "node-proposal-switch-"
RECOVERY_SEARCH_PREFIX = "node-proposal-recovery-search-"
RECOVERY_RELATION_PREFIX = "node-proposal-recovery-relation-"
ACQUIRE_PREFIX = "node-proposal-acquisition-"
HARD_BLOCK_PREFIX = "node-proposal-hard-block-"
REVISION_CONTINUATION_PREFIX = "node-proposal-review-revision-"

PROPOSAL_PRIMARY_OUTPUT = {
    EVIDENCE_BIND_CAPABILITY: "evidence_view_sha256",
    PROBLEM_ANCHOR_CAPABILITY: "anchor_sha256",
    HYPOTHESIS_COMPOSE_CAPABILITY: "candidate_sha256",
    HYPOTHESIS_RIVAL_CAPABILITY: "candidate_sha256",
    HYPOTHESIS_SELECT_CAPABILITY: "selected_candidate_sha256",
    METHOD_DESIGN_CAPABILITY: "method_sha256",
    EXPERIMENT_DESIGN_CAPABILITY: "experiment_plan_sha256",
    DESIGN_REVIEW_CAPABILITY: "ledger_sha256",
    DESIGN_REVISE_CAPABILITY: "revision_sha256",
    EXECUTION_CARD_CAPABILITY: "execution_card_sha256",
    SUBJECT_API_CAPABILITY: "collection_sha256",
    PRIMARY_GENERATE: "primary_implementation_sha256",
    PRIMARY_REVIEW: "primary_code_review_sha256",
    PRIMARY_RUN: "primary_execution_sha256",
    INDEPENDENT_GENERATE: "independent_implementation_sha256",
    INDEPENDENT_REVIEW: "independent_code_review_sha256",
    INDEPENDENT_RUN: "independent_execution_sha256",
    VERIFY: "verification_sha256",
    RESULT_REVIEW: "result_review_sha256",
    PAPER_COMPOSE_CAPABILITY: "manuscript_sha256",
    PAPER_REVIEW_CAPABILITY: "paper_review_sha256",
    PAPER_EXPORT_CAPABILITY: "paper_export_sha256",
}
PROPOSAL_CAPABILITIES = frozenset(PROPOSAL_PRIMARY_OUTPUT)

def active_nodes(plan):
    return [dict(n) for n in plan["nodes"] if n["state"] not in {"invalidated", "superseded"}]

def proposal_policy_obligations(plan):
    obligations = []
    for node in active_nodes(plan):
        if node['capability_id'] not in PROPOSAL_CAPABILITIES or node['state'] == 'verified':
            continue
        body = dict(kind='proposal_progress', subject_id=node['node_id'],
            status='blocked' if node['state'] == 'failed' else 'unsatisfied',
            legal_capabilities=[node['capability_id']], recovery_strategies=['satisfy_dependency'])
        obligations.append(dict(obligation_id='proposal-obligation-' + canonical_sha256(body), **body))
    return sorted(obligations, key=lambda item:item['obligation_id'])

def _proposal_gap_binding(
    evidence_view: Mapping[str, object],
    issues: Sequence[Mapping[str, object]],
) -> tuple[str, str]:
    view = validate_proposal_evidence_view(evidence_view)
    requested_ids = {
        str(evidence_id)
        for issue in issues
        for evidence_id in issue.get("evidence_ids", [])
    }
    if not requested_ids:
        raise ArtifactValidationError(
            "Proposal evidence gap lacks an explicit Evidence identity."
        )
    by_id = {str(item["evidence_id"]): item for item in view["evidence"]}
    if not requested_ids <= set(by_id):
        raise ArtifactValidationError(
            "Proposal evidence gap references Evidence outside the active view."
        )
    atom_ids = {str(by_id[evidence_id]["target_atom_id"]) for evidence_id in requested_ids}
    if len(atom_ids) != 1:
        raise ArtifactValidationError(
            "Proposal evidence gap spans multiple target atoms."
        )
    required_by_rule = {
        "hypothesis_evidence_gap": "boundary_condition",
        "method_evidence_gap": "boundary_condition",
    }
    rules = {str(issue.get("rule_id")) for issue in issues}
    required = {required_by_rule[rule] for rule in rules if rule in required_by_rule}
    if not rules or not rules <= set(required_by_rule) or len(required) != 1:
        raise ArtifactValidationError(
            "Proposal evidence gap rule has no deterministic relation requirement."
        )
    return next(iter(atom_ids)), next(iter(required))


class ProposalDesignCoordinator:
    coordinator_id = "api-research-coordinator-v1"
    capability_ids = PROPOSAL_CAPABILITIES

    def __init__(self, context):
        if not isinstance(context.store, NativeRoutingState) or not isinstance(context.workspace, ResearchArtifactReadView):
            raise ArtifactValidationError("Proposal coordinator requires a fixed native read view.")
        context.store.validate_context(context)
        self.context, self.state, self.workspace = context, context.store, context.workspace

    def _validate_context(self, context):
        if context.store is not self.state or context.workspace is not self.workspace:
            raise ArtifactValidationError("Proposal coordinator belongs to another read view.")
        self.state.validate_context(context)

    def owns(self, capability_id):
        return capability_id in self.capability_ids

    def derive_obligations(self, context):
        self._validate_context(context)
        return proposal_policy_obligations(context.plan)

    def prepare_actions(self, context):
        self._validate_context(context)
        actions = []
        for node in active_nodes(context.plan):
            if (node['state'] != 'ready'
                    or not (node['capability_id'] in self.capability_ids
                            or node['node_id'].startswith((REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX)))):
                continue
            from .preparation_planning import node_blockers
            if node_blockers(context, node):
                continue
            if self.scientific_rejection_exhausted(context, node):
                continue
            if node['capability_id'] == EXPERIMENT_DESIGN_CAPABILITY:
                # Scope is a Policy decision, not a runtime target setting.  A
                # fixed reason is carried with each legal action so the choice
                # is auditable even when the model only returns an action ID.
                scopes = (
                    ('exploratory', 'Bound the highest-impact uncertainty before committing to a complete experiment.'),
                    ('complete', 'Current evidence and execution prerequisites justify the complete experiment now.'),
                )
                view = context.store.view
                from .condition_aware_proposal import effective as condition_mode
                if condition_mode(view) is not None:
                    scopes = (('complete', 'Design a complete research proposal without execution; '
                               'test scientific conditions prospectively.'),)
                request = view.get('repair_requests', node['node_id'])
                frozen_repair = False
                if request is not None:
                    from .output_feedback import feedback_applicable
                    from .store_v2 import ObjectRef
                    feedback = view.get('output_feedback', request['feedback_id'])
                    if feedback_applicable(view, feedback, selected_repair_node=node['node_id']):
                        original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
                        if original['capability_id'] != node['capability_id']:
                            raise ArtifactValidationError('Repair capability differs from its original attempt.')
                        scopes = ((original['inputs']['experiment_scope'], original['inputs']['scope_reason']),)
                        frozen_repair = True
                revision = view.get('revision_selections', node['node_id'])
                if revision is not None and revision['purpose'] == 'revise':
                    from .execution_state import read_skill_execution
                    from .store_v2 import ObjectRef
                    request = view.get('revision_requests', revision['request_id'])
                    original = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
                    if original['capability_id'] != node['capability_id']:
                        raise ArtifactValidationError('Revision capability differs from its original attempt.')
                    scopes = ((original['inputs']['experiment_scope'], original['inputs']['scope_reason']),)
                    frozen_repair = True
                commitment_fields = {}
                from .experiment_commitment import enabled, design_materials, SCHEMA as commitment_schema
                if not frozen_repair and enabled(view):
                    commitment_fields = dict(experiment_commitment_schema=commitment_schema,
                                             commitment_materials=design_materials(context, node))
                for scope, reason in scopes:
                    actions.append(CapabilityActionDraft(
                        action_type='execute_skill',
                        capability_id=node['capability_id'],
                        plan_node_id=node['node_id'],
                        description=(f'Repair the frozen {scope} experiment output without changing its scope.'
                                     if frozen_repair else ('Write the complete prospective research design.'
                                         if condition_mode(view) is not None else
                                         f'Execute the {scope} experiment design selected by Policy.')),
                        execution_mode='policy',
                        fields={'experiment_scope': scope, 'scope_reason': reason, **commitment_fields},
                    ))
            else:
                actions.append(CapabilityActionDraft(
                    action_type='execute_skill', capability_id=node['capability_id'],
                    plan_node_id=node['node_id'], description='Execute the selected research action.',
                    execution_mode='kernel_auto'))
        return actions

    def scientific_rejection_exhausted(self, context, node, *, inputs=None):
        capability = node['capability_id']
        if capability not in self.capability_ids:
            return False  # Other coordinators own their input binding and repetition checks.
        from .research_work_policy import effective, full_input
        if hasattr(getattr(context.store, 'view', None), 'state_ref') and full_input(effective(context.store.view)):
            from .scientific_action_progress import repeated, CAPABILITIES
            if capability not in CAPABILITIES:
                return False
            values = self.prepare_invocation(context, node) if inputs is None else inputs
            return repeated(context.store.view, capability, values) is not None
        flag = {DESIGN_REVIEW_CAPABILITY:'accepted', RESULT_REVIEW:'scientifically_valid',
                PAPER_REVIEW_CAPABILITY:'accepted'}.get(capability)
        if flag is None:
            return False
        prior = [entry for entry in execution_history(context.store)
                 if entry['skill_invocation']['capability_id'] == capability
                 and entry['skill_result']['status'] == 'completed']
        if sum(entry['skill_result']['outputs'].get(flag) is False for entry in prior) < 3:
            return False
        if inputs is None:
            inputs = self.prepare_invocation(context, node)
        # The prior refusal is diagnostic context, not a new scientific design.
        def key(values):
            return canonical_sha256({k:v for k,v in values.items() if k != 'research_review_sha256'})
        identity, count = key(inputs), 0
        for entry in reversed(prior):
            call, result = entry['skill_invocation'], entry['skill_result']
            if (call['capability_id'] != capability or key(call['inputs']) != identity
                    or result['status'] != 'completed'):
                continue
            if result['outputs'][flag]:
                return False
            if capability == PAPER_REVIEW_CAPABILITY and not result['outputs']['requires_research_revision']:
                continue
            count += 1
            if count >= 3:
                return True
        return False

    @staticmethod
    def choice(node, description, **cycle):
        fields = {key:node[key] for key in ('node_id','capability_id','dependencies','state')}
        action = dict(action_type='propose_plan_delta', capability_id=node['capability_id'],
            plan_node_id=node['node_id'], description=description + '\n<node>\n'
            + canonical_json_bytes(fields).decode().strip() + '\n</node>\n<materials>\n'
            + json.dumps(['proposal:' + node['node_id']]) + '\n</materials>')
        action.update(cycle)
        return action

    def result_cycle_choices(self, context):
        from .experiment_commitment import enabled
        modern = enabled(context.store.view)
        active = {n['node_id'] for n in context.plan['nodes'] if n['state']=='verified'}
        reviews = [
            item for item in execution_history(context.store)
            if item['skill_invocation']['capability_id'] == RESULT_REVIEW
            and item['skill_result']['status'] == 'completed'
            and (not modern or item['skill_invocation']['plan_node_id'] in active)
        ]
        if not reviews:
            return []
        source = reviews[-1]
        outputs = source['skill_result']['outputs']
        review_sha = outputs['result_review_sha256']
        review = self.workspace.read_json(review_sha)
        if review['scientifically_valid'] is not True:
            return []
        from .result_action_intent import SCHEMA as intent_schema
        previous = [self.workspace.read_json(ref.sha256) for _,ref in context.store.view.references('research_cycles')
            if self.workspace.read_json(ref.sha256)['parent_result_review_sha256']==review_sha]
        if previous:
            latest=max(previous,key=lambda row:row['source_state_ref']['sequence'])
            from .policy_evidence_need import feedback, pending
            returned = modern and not pending(context.store.view) and any(
                row['request']['target_artifact_sha256']==review_sha
                and (turn := context.store.view.get('turn_decisions',
                    row['request']['budget_scope']['turn_id'])) is not None
                and turn['source_state_ref']==latest['source_state_ref']
                and turn['selected_action'].get('cycle_parent_result_review_sha256')==review_sha
                and turn['selected_action'].get('cycle_action')=='supplement_evidence'
                for row in feedback(context.store.view))
            if latest['action']!='supplement_evidence' or not returned:
                return []
        node_id = source['skill_invocation']['plan_node_id']
        common = dict(
            **({'result_action_intent_schema': intent_schema} if modern else {}),
            cycle_parent_result_review_sha256=review_sha,
            cycle_preserved_prefix=[review_sha],
            cycle_invalidated_suffix=[],
        )
        paper = research_node(
            PAPER_COMPOSE_CAPABILITY,
            [node_id],
            {'result_review_sha256': review_sha, 'w08_action': 'prepare_paper'},
            state='pending',
        )
        revise = research_node(
            DESIGN_REVIEW_CAPABILITY,
            [node_id],
            {'result_review_sha256': review_sha, 'w08_action': 'revise_proposal'},
            state='pending',
        )
        expand = research_node(
            EXPERIMENT_DESIGN_CAPABILITY if modern else DESIGN_REVIEW_CAPABILITY,
            [node_id],
            {'result_review_sha256': review_sha, 'w08_action': 'expand_experiment'},
            state='pending',
        )
        supplement = research_node(
            DESIGN_REVIEW_CAPABILITY,
            [node_id],
            {'result_review_sha256': review_sha, 'w08_action': 'supplement_evidence'},
            state='pending',
        )
        choices = []
        from .research_cycle import paper_ready
        if paper_ready(context.store.view, {
                'review_sha256': review_sha,
                'review': review,
                'execution_card': self.workspace.read_json(review['execution_card_sha256']),
        }):
            choices.append(self.choice(
                    paper,
                    'Prepare a paper from this scientifically valid result. Limitations and unresolved issues remain visible.',
                    cycle_action='prepare_paper',
                    next_objective='Prepare a traceable paper from this valid result and its limitations.',
                    cycle_reason='Valid result is ready for an explicit publication decision.',
                    cycle_completion_conditions=[
                        'An accepted paper export binds this result and its limitations.',
                    ],
                    **common,
                ))
        choices.extend([
            self.choice(
                supplement,
                'Supplement the evidence supporting this valid result before changing the proposal. ',
                cycle_action='supplement_evidence',
                question='Which declared limitation or unresolved comparison in this result requires source-bound evidence?',
                purpose='Resolve the result limitation with source-bound evidence before changing the proposal.',
                next_objective='Add bounded evidence for the result limitation or unresolved comparison.',
                cycle_reason='The result is valid but its evidence boundary remains narrower than the research question.',
                cycle_completion_conditions=[
                    'A new evidence review resolves or records the declared limitation.',
                ],
                **common,
            ),
            self.choice(
                revise,
                'Reassess the design against this valid result and revise only the affected scientific scope.',
                cycle_action='revise_proposal',
                next_objective='Use the valid result to revise the affected hypothesis, method or design.',
                cycle_reason='A valid result changes the evidence basis for the current design.',
                cycle_completion_conditions=[
                    'A reviewed design revision states the affected hypotheses and execution preconditions.',
                ],
                **common,
            ),
            self.choice(
                expand,
                'Create a bounded diagnostic experiment with a specific purpose derived from this valid result.',
                cycle_action='expand_experiment',
                next_objective='Run one bounded diagnostic experiment with a stated decision purpose.',
                cycle_reason='The current result leaves one specific research question unresolved.',
                cycle_completion_conditions=[
                    'A new execution card completes and its analysis result is independently reviewed.',
                ],
                **common,
            ),
        ])
        if modern:
            from .policy_evidence_need import bind_option
            from .task_control import RESEARCH_REQUEST_CAPABILITY
            choices = [bind_option(context.store.view, dict(a, action_type='research_request',
                capability_id=RESEARCH_REQUEST_CAPABILITY, plan_node_id=node_id, request_kind='evidence_need'), review_sha)
                if a.get('cycle_action') == 'supplement_evidence' else a for a in choices]
            choices = [a for a in choices if not a.get('evidence_need_schema') or a['need_fields']]
        return choices

    def research_request_choices(self, context):
        """Expose concrete optional needs in v8; historical menus retain reviewed-gap semantics."""
        from .experiment_commitment import enabled
        from .condition_aware_proposal import composition_enabled
        composition = composition_enabled(context.store.view)
        if not composition and enabled(context.store.view):
            from .policy_evidence_need import choices
            return choices(context)
        from .task_control import research_request_action, research_request_for_node
        from .discovery_planning import CAPABILITIES as DISCOVERY_CAPABILITIES
        nodes = {str(item['node_id']): item for item in context.plan['nodes']}
        reviews = [
            item for item in execution_history(context.store)
            if item['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY
            and item['skill_result']['status'] == 'completed'
        ]
        if not reviews:
            return []
        latest = reviews[-1]
        if composition:
            from .policy_evidence_need import pending
            from .task_control import active_direction
            if (nodes.get(latest['skill_invocation']['plan_node_id'], {}).get('state') != 'verified'
                    or pending(context.store.view) or active_direction(context.store.view) is None
                    or any(n['state'] in {'ready', 'pending'} for n in nodes.values())):
                return []
        ledger_sha = latest['skill_result']['outputs'].get('ledger_sha256')
        if not isinstance(ledger_sha, str):
            return []
        ledger = validate_proposal_issue_ledger(self.workspace.read_json(ledger_sha))
        gaps = [issue for issue in ledger['issues']
                if issue['status'] == 'open' and issue['required_action'] == 'request_evidence']
        if not gaps:
            return []
        if composition:
            from .policy_evidence_need import bind_option, SCHEMA
            option = bind_option(context.store.view, research_request_action(
                plan_node_id=latest['skill_invocation']['plan_node_id'], request_kind='evidence_need',
                question='State the concrete missing information for the open Review evidence issue in evidence_need.',
                purpose='Reassess the bound Review issue using source observations and unresolved limits; a returned result does not close it.',
                description='Optionally supplement evidence for this committed Review issue through the existing bounded evidence pipeline.'), ledger_sha, schema=SCHEMA)
            return [option] if option['need_fields'] else []
        discovery = [node for node in nodes.values()
                     if node['state'] == 'verified'
                     and node['capability_id'] in set(DISCOVERY_CAPABILITIES) | {TOPIC_FRAME_CAPABILITY}
                     and research_request_for_node(context.store.view, node['node_id']) is None]
        if not discovery:
            return []
        focus = sorted(discovery, key=lambda item: str(item['node_id']))[-1]
        issue = sorted(gaps, key=lambda item: str(item['issue_id']))[0]
        question = str(issue['message']).strip()
        if not question:
            question = 'Which source-bound observation resolves the reviewed evidence gap?'
        return [research_request_action(
            plan_node_id=focus['node_id'],
            request_kind='evidence_need',
            question=question,
            purpose='Resolve the reviewed evidence gap before changing the Proposal.',
            description='Request one bounded source-bound evidence search for the open design-review gap.',
        )]

    def progression_choices(self, context):
        nodes = {n['node_id']:n for n in context.plan['nodes']}
        done = [e for e in execution_history(context.store)
                if e['skill_invocation']['capability_id'] in self.capability_ids
                and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified'
                and e['skill_result']['status'] == 'completed']
        if not done:
            return []
        source = done[-1]
        from .research_revision import invocation_request
        request = invocation_request(context.store.view, source['skill_invocation']['invocation_id'])
        if request is not None:
            outcome = context.store.view.get('revision_outcomes', request['request_id'])
            if outcome is not None and outcome['schema_version']=='edara.research-revision-outcome/v1' and not outcome['replacements']:
                from .execution_state import read_skill_execution
                from .store_v2 import ObjectRef
                original = read_skill_execution(context.store.view, ObjectRef.parse(request['execution_ref']))
                previous = self.successors(context, original)
                if all(n['node_id'] in nodes and nodes[n['node_id']]['state'] == 'verified'
                       for n in previous):
                    return []
        candidates = self.successors(context, source)
        result = []
        for candidate in candidates:
            if candidate['node_id'] in nodes or candidate['capability_id'] not in context.task_root['allowed_capabilities']:
                continue
            if self.scientific_rejection_exhausted(context, candidate):
                continue
            description = 'Continue from the committed research result.'
            capability = source['skill_invocation']['capability_id']
            field = {RESULT_REVIEW:'result_review_sha256', PAPER_REVIEW_CAPABILITY:'paper_review_sha256'}.get(capability)
            if candidate['capability_id'] == DESIGN_REVIEW_CAPABILITY and field is not None:
                review = self.workspace.read_json(source['skill_result']['outputs'][field])
                description = ('Reassess the frozen design against these scientific review issues; '
                    'the Policy may then revise the bound design or supplement its evidence. '
                    + json.dumps(dict(review_sha256=source['skill_result']['outputs'][field],
                        issues=review['issues']), ensure_ascii=True, separators=(',', ':')))
            result.append(self.choice(candidate, description))
        return result

    def joint_review_choices(self, context):
        """Expose reviewed alternatives without placing unselected work in the plan."""
        nodes = {n['node_id']: n for n in context.plan['nodes']}
        from .research_work_policy import effective, full_input
        development = hasattr(getattr(context.store, 'view', None), 'state_ref') and full_input(effective(context.store.view))
        blocked = {n['node_id'] for n in nodes.values() if n['state'] == 'ready'
            and self.scientific_rejection_exhausted(context, n)}
        if development:
            while True:
                children = {n['node_id'] for n in nodes.values() if n['state'] == 'pending'
                    and any(d in blocked for d in n['dependencies'])}
                if children <= blocked:
                    break
                blocked.update(children)
        if any(n['state'] in {'pending','ready'} and n['node_id'] not in blocked for n in nodes.values()):
            return []
        reviews = [e for e in execution_history(context.store)
                   if e['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY
                   and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified']
        cycles = self.result_cycle_choices(context)
        if cycles:
            return cycles
        progression = self.progression_choices(context)
        if progression:
            return progression
        if not reviews:
            return []
        review = reviews[-1]
        from .scientific_dialogue import enabled
        if enabled(context.store.view):
            from .proposal_final_adjudication import terminal_review
            if terminal_review(context.store.view, review['skill_invocation']['inputs']) is not None:
                return []
        node_id = review['skill_invocation']['plan_node_id']
        ledger_sha = review['skill_result']['outputs']['ledger_sha256']
        ledger = validate_proposal_issue_ledger(self.workspace.read_json(ledger_sha))
        issues = [item for item in ledger['issues'] if item['status'] == 'open']
        if not issues:
            return []
        choices = []

        def offer(capability, dependencies, qualifier, prefix, description):
            node = research_node(capability, dependencies, qualifier, state='pending')
            node['node_id'] = prefix + canonical_sha256(qualifier)
            if node['node_id'] in nodes or capability not in context.task_root['allowed_capabilities']:
                return
            if self.scientific_rejection_exhausted(context, node):
                return
            fields = {key: node[key] for key in ('node_id', 'capability_id', 'dependencies', 'state')}
            choices.append(dict(action_type='propose_plan_delta', capability_id=capability,
                plan_node_id=node['node_id'], description=description + '\n<node>\n'
                + canonical_json_bytes(fields).decode().strip() + '\n</node>\n<materials>\n'
                + json.dumps(['proposal:' + node['node_id']]) + '\n</materials>'))

        gaps = [item for item in issues if item['required_action'] == 'request_evidence']
        from .proposal_consumer import joint
        joint_consumer = joint(context.store.view)
        if gaps and not joint_consumer:
            from .store_v2 import ObjectRef
            from .research_evidence_contracts import EVIDENCE_GAP_SCHEMA
            gap_refs = [ObjectRef.parse(raw) for _, ref in context.store.view.references('action_attempts')
                        for attempt in [context.store.view.read_object(ref)] if attempt['plan_node_id'] == node_id
                        for raw in attempt['output_artifacts']
                        if raw['object_schema'] == EVIDENCE_GAP_SCHEMA]
            if len(gap_refs) != 1:
                raise ArtifactValidationError('Joint review requires one source-bound evidence gap.')
            qualifier = {'gap_sha256': gap_refs[0].sha256, 'source_node': node_id}
            focus = next(n for n in nodes.values()
                         if n['capability_id'] == ATOM_FOCUS_CAPABILITY and n['state'] == 'verified')
            offer(QUERY_PLAN_CAPABILITY, [focus['node_id']],
                  {**qualifier, 'strategy': 'request_w11_evidence'}, REQUEST_EVIDENCE_PREFIX,
                  'Search for evidence required by the joint design review.')
            parsed = [e['skill_invocation']['plan_node_id'] for e in execution_history(context.store)
                      if e['skill_invocation']['capability_id'] == PDF_PARSE_CAPABILITY
                      and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified']
            if parsed:
                dependencies = [parsed[-1], focus['node_id'], *sorted(n['node_id'] for n in nodes.values()
                    if n['capability_id'] == EVIDENCE_QUERY_CAPABILITY and n['state'] == 'verified')]
                offer(EVIDENCE_STATEMENT_CAPABILITY, dependencies,
                      {**qualifier, 'strategy': 'reinspect_existing_fulltext'}, REOPEN_SEARCH_PREFIX,
                      'Reinspect the existing full text for the reviewed evidence gap.')
            offer(DESIGN_REVISE_CAPABILITY, [node_id],
                  {**qualifier, 'strategy': 'narrow_hypothesis'}, NARROW_PREFIX,
                  'Narrow the claim and design to the available evidence.')
            offer(HYPOTHESIS_RIVAL_CAPABILITY, [node_id],
                  {**qualifier, 'strategy': 'switch_hypothesis'}, SWITCH_PREFIX,
                  'Generate an alternative hypothesis from the reviewed evidence.')
        classes = {item['failure_class'] for item in issues if item['required_action'] != 'request_evidence'}
        strategies = [('narrow', 'overclaim'), ('method', 'method_error'),
                      ('experiment', 'experiment_unidentifiable')]
        offered = [strategy for strategy, failure in strategies if failure in classes]
        if (classes or gaps and joint_consumer) and development:
            offered = list(dict.fromkeys([*offered, 'method', 'experiment', 'narrow']))
        elif classes and not offered:
            offered = ['experiment']
        for strategy in offered:
            offer(DESIGN_REVISE_CAPABILITY, [node_id], {'ledger_sha256': ledger_sha, 'strategy': strategy},
                  f'node-proposal-revise-{strategy}-',
                  f'Revise the {strategy} issue recorded by the independent joint design review.')
        return choices

    def adjudication_choice(self, context):
        """Return one Policy route only after three committed response rounds."""
        from .proposal_w06 import adjudication_available
        return adjudication_available(context.store.view)

    @staticmethod
    def execution_by_node(
        store: NativeRoutingState, plan: Mapping[str, object]
    ) -> dict[str, Mapping[str, object]]:
        active_ids = {
            str(item["node_id"])
            for item in plan["nodes"]
            if item["state"] not in {"invalidated", "superseded"}
        }
        result: dict[str, Mapping[str, object]] = {}
        for execution in execution_history(store):
            node_id = str(execution["skill_invocation"]["plan_node_id"])
            if node_id in active_ids:
                result[node_id] = execution
        return result

    def dependency_execution(
        self,
        *,
        store: NativeRoutingState,
        plan: Mapping[str, object],
        node: Mapping[str, object],
        capabilities: Sequence[str],
    ) -> Mapping[str, object]:
        by_node = self.execution_by_node(store, plan)
        matches = [
            by_node[str(dependency)]
            for dependency in node["dependencies"]
            if str(dependency) in by_node
            and by_node[str(dependency)]["skill_invocation"]["capability_id"]
            in capabilities
        ]
        if len(matches) != 1:
            raise ArtifactValidationError(
                "Proposal action does not bind exactly one dependency execution."
            )
        return matches[0]

    def ancestor_execution(
        self,
        *,
        store: NativeRoutingState,
        plan: Mapping[str, object],
        node: Mapping[str, object],
        capabilities: Sequence[str],
        required=True,
    ) -> Mapping[str, object] | None:
        nodes = {str(item["node_id"]): item for item in plan["nodes"]}
        by_node = self.execution_by_node(store, plan)
        frontier = [str(item) for item in node["dependencies"]]
        visited: set[str] = set()
        while frontier:
            layer = []
            for candidate_id in frontier:
                if candidate_id in visited:
                    continue
                visited.add(candidate_id)
                execution = by_node.get(candidate_id)
                if (
                    execution is not None
                    and execution["skill_invocation"]["capability_id"] in capabilities
                ):
                    layer.append(execution)
            if layer:
                if len(layer) != 1:
                    raise ArtifactValidationError(
                        "Proposal action has ambiguous ancestor executions."
                    )
                return layer[0]
            frontier = [
                str(dependency)
                for candidate_id in frontier
                if candidate_id in nodes
                for dependency in nodes[candidate_id]["dependencies"]
            ]
        if not required:
            return None
        raise ArtifactValidationError("Proposal ancestor execution is missing.")

    def latest_execution_output(
        self,
        store: NativeRoutingState,
        choices: Sequence[tuple[str, str]],
        *,
        plan: Mapping[str, object] | None = None,
    ) -> str:
        active_ids = None
        if plan is not None:
            active_ids = {
                str(item["node_id"])
                for item in plan["nodes"]
                if item["state"] not in {"invalidated", "superseded"}
            }
        for execution in reversed(execution_history(store)):
            if (
                active_ids is not None
                and str(execution["skill_invocation"]["plan_node_id"])
                not in active_ids
            ):
                continue
            capability = str(execution["skill_invocation"]["capability_id"])
            outputs = execution["skill_result"]["outputs"]
            for expected_capability, field in choices:
                if capability == expected_capability and field in outputs:
                    return str(outputs[field])
        raise ArtifactValidationError("Proposal dependency output is missing.")

    def bound_attempt(
        self, *, head: Mapping[str, object], digest: str, capability: str
    ) -> Mapping[str, object]:
        matches = [
            reference
            for reference in head["records"]["action_attempts"]
            if str(reference["sha256"]) == digest
        ]
        if len(matches) != 1:
            raise ArtifactValidationError(
                "Proposal continuation does not bind one ActionAttempt."
            )
        attempt = self.state.read_object(
            matches[0], expected_kind="action_attempt"
        )
        if attempt["action_type"] != capability:
            raise ArtifactValidationError(
                "Proposal continuation ActionAttempt capability differs."
            )
        return attempt

    def bound_revision_artifacts(
        self,
        *,
        head: Mapping[str, object],
        plan: Mapping[str, object],
        node: Mapping[str, object],
    ) -> dict[str, str]:
        digest = str(node["node_id"]).removeprefix(REVISION_CONTINUATION_PREFIX)
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ArtifactValidationError(
                "Proposal revision continuation lacks an ActionAttempt hash."
            )
        attempt = self.bound_attempt(
            head=head, digest=digest, capability=DESIGN_REVISE_CAPABILITY
        )
        source_node = next(
            (
                item
                for item in plan["nodes"]
                if item["node_id"] == attempt["plan_node_id"]
            ),
            None,
        )
        if source_node is None or source_node["state"] != "invalidated":
            raise ArtifactValidationError(
                "Proposal revision continuation source is not the pivoted node."
            )
        validators = {
            "candidate_sha256": validate_hypothesis_candidate,
            "experiment_plan_sha256": validate_experiment_plan,
            "hypothesis_set_sha256": validate_hypothesis_set,
            "ledger_sha256": validate_proposal_issue_ledger,
            "method_sha256": validate_method_design,
            "revision_sha256": validate_proposal_revision,
        }
        found: dict[str, str] = {}
        for reference in attempt["output_artifacts"]:
            try:
                value = self.workspace.read_json(str(reference["sha256"]))
            except (ArtifactValidationError, OSError):
                continue
            for name, validator in validators.items():
                try:
                    validator(value)
                except ArtifactValidationError:
                    continue
                if name in found:
                    raise ArtifactValidationError(
                        "Proposal revision continuation artifact is ambiguous."
                    )
                found[name] = str(reference["sha256"])
        required = {
            "candidate_sha256",
            "experiment_plan_sha256",
            "ledger_sha256",
            "method_sha256",
            "revision_sha256",
        }
        if not required <= set(found):
            raise ArtifactValidationError(
                "Proposal revision continuation artifacts are incomplete."
            )
        return found

    def latest_typed_artifact(
        self,
        head: Mapping[str, object],
        validator: object,
        *,
        plan: Mapping[str, object] | None = None,
    ) -> str:
        if plan is None:
            plan = self.context.plan
        active_ids = {
            str(item["node_id"])
            for item in plan["nodes"]
            if item["state"] not in {"invalidated", "superseded"}
        }
        attempts = []
        for reference in head["records"]["action_attempts"]:
            attempt = self.state.read_object(
                reference, expected_kind="action_attempt"
            )
            if str(attempt["plan_node_id"]) in active_ids:
                attempts.append(attempt)
        for attempt in reversed(attempts):
            for artifact in reversed(attempt["output_artifacts"]):
                try:
                    value = self.workspace.read_json(str(artifact["sha256"]))
                    validator(value)  # type: ignore[operator]
                except (ArtifactValidationError, OSError):
                    continue
                return str(artifact["sha256"])
        raise ArtifactValidationError("Proposal typed dependency artifact is missing.")

    def reusable_collection(self, context, card_execution):
        """Reuse only the collection bound to the scientific refusal being revised."""
        nodes = {node['node_id']:node for node in context.plan['nodes']}
        card_node = nodes[card_execution['skill_invocation']['plan_node_id']]
        revisions = [nodes[key] for key in card_node['dependencies']
                     if key.startswith(REVISION_CONTINUATION_PREFIX)]
        if len(revisions) != 1:
            return None
        revision_node = revisions[0]
        bound = self.bound_revision_artifacts(head=context.head, plan=context.plan, node=revision_node)
        revision = validate_proposal_revision(self.workspace.read_json(bound['revision_sha256']))
        if (revision['changes'] != ['experiment'] or any(
                revision['base'][key] != revision['revised'][key] for key in ('hypothesis','method'))):
            return None
        old = self.workspace.read_json(revision['base']['experiment'])
        new = self.workspace.read_json(revision['revised']['experiment'])
        changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        if changed != {'analysis_plan', 'plan_id'}:
            return None
        attempt = self.bound_attempt(head=context.head,
            digest=revision_node['node_id'].removeprefix(REVISION_CONTINUATION_PREFIX),
            capability=DESIGN_REVISE_CAPABILITY)
        source_dependencies = nodes[attempt['plan_node_id']]['dependencies']
        sources = [entry for entry in execution_history(context.store)
                   if entry['skill_invocation']['plan_node_id'] in source_dependencies
                   and entry['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY]
        if len(sources) != 1:
            raise ArtifactValidationError('Analysis revision lacks its original design review.')
        review_sha = sources[0]['skill_invocation']['inputs']['research_review_sha256']
        if review_sha == ZERO_SHA256:
            return None
        review = self.workspace.read_json(review_sha)
        from .api_analysis import REVIEW_SCHEMA, validate_collection_binding
        from .paper_phase import PAPER_REVIEW_SCHEMA
        if review['schema_version'] == REVIEW_SCHEMA:
            binding = review
        elif review['schema_version'] == PAPER_REVIEW_SCHEMA:
            binding = self.workspace.read_json(review['materials_sha256'])['bindings']
        else:
            raise ArtifactValidationError('Analysis revision has an unsupported scientific refusal.')
        reviewed_card = self.workspace.read_json(binding['execution_card_sha256'])
        if reviewed_card['experiment_plan_sha256'] != revision['base']['experiment']:
            raise ArtifactValidationError('Analysis revision differs from its refused experiment.')
        collection = self.workspace.read_json(binding['collection_sha256'])
        collection_card = self.workspace.read_json(collection['execution_card_sha256'])
        card_sha = card_execution['skill_result']['outputs']['execution_card_sha256']
        card = self.workspace.read_json(card_sha)
        validate_collection_binding(card, collection, collection_card)
        return dict(execution_card_sha256=card_sha, collection_sha256=binding['collection_sha256'],
                    analysis_plan_sha256=canonical_sha256(card['analysis_plan']))

    def prepare_invocation(self, context, node, *, analysis_version=None):
        self._validate_context(context)
        capability = node['capability_id']
        plan, store = context.plan, context.store
        def dependency(*caps):
            return self.dependency_execution(store=store, plan=plan, node=node, capabilities=caps)
        def ancestor(*caps):
            return self.ancestor_execution(store=store, plan=plan, node=node, capabilities=caps)
        def out(e, key):
            return e['skill_result']['outputs'][key]
        def inp(e, key):
            return e['skill_invocation']['inputs'][key]
        from .condition_aware_proposal import effective as condition_mode
        conditioned = condition_mode(context.store.view) is not None
        if conditioned and capability == HYPOTHESIS_COMPOSE_CAPABILITY:
            parent = dependency(PROBLEM_ANCHOR_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY)
            if parent['skill_invocation']['capability_id'] == PROBLEM_ANCHOR_CAPABILITY:
                return dict(anchor_sha256=out(parent, 'anchor_sha256'),
                    evidence_view_sha256=inp(parent, 'evidence_view_sha256'),
                    hypothesis_set_sha256=ZERO_SHA256, comparison_sha256=ZERO_SHA256)
            if out(parent, 'outcome') != 'revise':
                raise StateStoreError('Candidate revision requires an independent targeted comparison.')
            return dict(anchor_sha256=inp(parent, 'anchor_sha256'),
                evidence_view_sha256=inp(parent, 'evidence_view_sha256'),
                hypothesis_set_sha256=inp(parent, 'hypothesis_set_sha256'),
                comparison_sha256=out(parent, 'comparison_sha256'))
        if conditioned and capability == HYPOTHESIS_SELECT_CAPABILITY:
            source = dependency(HYPOTHESIS_COMPOSE_CAPABILITY)
            from .condition_aware_proposal import composition_enabled
            return dict(anchor_sha256=inp(source, 'anchor_sha256'),
                evidence_view_sha256=inp(source, 'evidence_view_sha256'),
                hypothesis_set_sha256=out(source, 'hypothesis_set_sha256'),
                **({'previous_comparison_sha256': inp(source, 'comparison_sha256')}
                   if composition_enabled(context.store.view) else {}))
        if capability == EVIDENCE_BIND_CAPABILITY:
            from .native_proposal_state import binding_inputs
            return binding_inputs(context.store.view)
        if capability == PROBLEM_ANCHOR_CAPABILITY:
            source = dependency(EVIDENCE_BIND_CAPABILITY)
            scope = source['skill_result']['outputs'].get('scope_sha256')
            if scope is None:
                scope = self.latest_execution_output(store, [('research.topic.frame','scope_sha256')], plan=plan)
            return dict(evidence_view_sha256=out(source,'evidence_view_sha256'), scope_sha256=scope)
        if capability in {HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY}:
            anchor = ancestor(PROBLEM_ANCHOR_CAPABILITY)
            set_sha = ZERO_SHA256
            if capability == HYPOTHESIS_RIVAL_CAPABILITY:
                selection = ancestor(HYPOTHESIS_SELECT_CAPABILITY)
                set_sha = out(selection,'selected_hypothesis_set_sha256')
            return dict(anchor_sha256=out(anchor,'anchor_sha256'),
                evidence_view_sha256=inp(anchor,'evidence_view_sha256'), hypothesis_set_sha256=set_sha)
        if capability == HYPOTHESIS_SELECT_CAPABILITY:
            source = dependency(HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY)
            return dict(candidate_sha256=out(source,'candidate_sha256'),
                evidence_view_sha256=inp(source,'evidence_view_sha256'),
                hypothesis_set_sha256=out(source,'hypothesis_set_sha256'))
        if capability == METHOD_DESIGN_CAPABILITY:
            selection = dependency(HYPOTHESIS_SELECT_CAPABILITY)
            if conditioned and out(selection, 'outcome') != 'selected':
                raise StateStoreError('An unselected candidate comparison cannot proceed to method design.')
            return dict(candidate_sha256=out(selection,'selected_candidate_sha256'),
                evidence_view_sha256=inp(selection,'evidence_view_sha256'),
                hypothesis_set_sha256=out(selection,'selected_hypothesis_set_sha256'),
                **({'comparison_sha256': out(selection, 'comparison_sha256')} if conditioned else {}))
        if capability == EXPERIMENT_DESIGN_CAPABILITY:
            from .turn_state import pending_turn
            pending = pending_turn(context.store.view)
            if pending is None:
                raise StateStoreError('Experiment design requires a committed Policy turn.')
            selected = pending.get('selected_action', {})
            if (selected.get('capability_id') != EXPERIMENT_DESIGN_CAPABILITY
                    or selected.get('plan_node_id') != node['node_id']
                    or selected.get('experiment_scope') not in {'exploratory', 'complete'}
                    or not isinstance(selected.get('scope_reason'), str)
                    or not selected.get('scope_reason', '').strip()):
                raise StateStoreError('Experiment design lacks the selected Policy scope.')
            scope = selected['experiment_scope']
            scope_reason = selected['scope_reason']
            source_state_ref = dict(pending['source_state_ref'])
            policy_view = pending.get('policy_view_ref')
            if not isinstance(policy_view, Mapping) or not isinstance(policy_view.get('sha256'), str):
                raise StateStoreError('Experiment design lacks its Policy view binding.')
            policy_view_sha256 = policy_view['sha256']
            from .skill_contracts import canonical_sha256
            scope_state_ref_sha256 = canonical_sha256(source_state_ref)
            if node['node_id'].startswith('node-proposal-w06-experiment-'):
                adjudications = [
                    self.workspace.read_json(ref.sha256)
                    for _, ref in context.store.view.references('proposal_adjudications')
                ]
                if len(adjudications) != 1:
                    raise ArtifactValidationError(
                        'W06 experimental handoff requires one adjudication.'
                    )
                adjudication = adjudications[0]
                return dict(
                    candidate_sha256=adjudication['candidate_sha256'],
                    evidence_view_sha256=adjudication['evidence_view_sha256'],
                    method_sha256=adjudication['method_sha256'],
                    experiment_scope=scope,
                    scope_reason=scope_reason,
                    policy_view_sha256=policy_view_sha256,
                    scope_state_ref_sha256=scope_state_ref_sha256,
                )
            from .experiment_commitment import enabled
            if enabled(context.store.view) and any(n['node_id'] in node['dependencies']
                    and n['capability_id'] == RESULT_REVIEW for n in plan['nodes']):
                reviewed = dependency(RESULT_REVIEW)
                review = self.workspace.read_json(out(reviewed, 'result_review_sha256'))
                card = self.workspace.read_json(review['execution_card_sha256'])
                return {**{key: card[key] for key in ('candidate_sha256', 'method_sha256', 'evidence_view_sha256')},
                    'experiment_scope':scope, 'scope_reason':scope_reason, 'policy_view_sha256':policy_view_sha256,
                    'scope_state_ref_sha256':scope_state_ref_sha256}
            method = ancestor(METHOD_DESIGN_CAPABILITY)
            return dict(candidate_sha256=inp(method,'candidate_sha256'),
                evidence_view_sha256=inp(method,'evidence_view_sha256'), method_sha256=out(method,'method_sha256'),
                experiment_scope=scope, scope_reason=scope_reason,
                policy_view_sha256=policy_view_sha256,
                scope_state_ref_sha256=scope_state_ref_sha256,
                **({'comparison_sha256': inp(method, 'comparison_sha256')} if conditioned else {}))
        if capability == DESIGN_REVIEW_CAPABILITY:
            research_review_sha = ZERO_SHA256
            if node['node_id'].startswith(REVISION_CONTINUATION_PREFIX):
                revised = self.bound_revision_artifacts(head=context.head, plan=plan, node=node)
                candidate_sha, method_sha, experiment_sha = (revised[k] for k in
                    ('candidate_sha256','method_sha256','experiment_plan_sha256'))
                view_sha = self.workspace.read_json(candidate_sha)['evidence_view_sha256']
            elif any(n['node_id'] in node['dependencies'] and n['capability_id'] in
                     {RESULT_REVIEW, PAPER_REVIEW_CAPABILITY} for n in plan['nodes']):
                source = ancestor(EXECUTION_CARD_CAPABILITY)
                candidate_sha, view_sha, method_sha, experiment_sha = (inp(source,k) for k in
                    ('candidate_sha256','evidence_view_sha256','method_sha256','experiment_plan_sha256'))
                rejected = dependency(RESULT_REVIEW, PAPER_REVIEW_CAPABILITY)
                key = ('result_review_sha256' if rejected['skill_invocation']['capability_id'] == RESULT_REVIEW
                       else 'paper_review_sha256')
                research_review_sha = out(rejected, key)
            else:
                source = ancestor(EXPERIMENT_DESIGN_CAPABILITY)
                candidate_sha, view_sha, method_sha = (inp(source,k) for k in
                    ('candidate_sha256','evidence_view_sha256','method_sha256'))
                experiment_sha = out(source,'experiment_plan_sha256')
            return dict(candidate_sha256=candidate_sha, evidence_view_sha256=view_sha,
                experiment_plan_sha256=experiment_sha, method_sha256=method_sha,
                **({'comparison_sha256': out(ancestor(HYPOTHESIS_SELECT_CAPABILITY), 'comparison_sha256')} if conditioned else {}),
                research_review_sha256=research_review_sha)
        if capability == DESIGN_REVISE_CAPABILITY:
            review = dependency(DESIGN_REVIEW_CAPABILITY)
            return {**{k:inp(review,k) for k in ('candidate_sha256','evidence_view_sha256',
                'experiment_plan_sha256','method_sha256')},
                'ledger_sha256':out(review,'ledger_sha256'),
                'strategy_code':0 if 'narrow' in node['node_id'] else 1 if 'method' in node['node_id'] else 2}
        if capability == EXECUTION_CARD_CAPABILITY:
            source = dependency(DESIGN_REVIEW_CAPABILITY)
            return {k:inp(source,k) for k in ('candidate_sha256','evidence_view_sha256',
                'experiment_plan_sha256','method_sha256')}
        if capability == SUBJECT_API_CAPABILITY:
            return dict(execution_card_sha256=out(dependency(EXECUTION_CARD_CAPABILITY),'execution_card_sha256'))
        if capability in ANALYSIS_CAPABILITIES:
            source = ancestor(SUBJECT_API_CAPABILITY, EXECUTION_CARD_CAPABILITY)
            inputs = ({key:out(source,key) for key in BASE}
                if source['skill_invocation']['capability_id'] == SUBJECT_API_CAPABILITY
                else self.reusable_collection(context, source))
            if inputs is None:
                raise ArtifactValidationError('Analysis lacks a collected or explicitly reused dataset.')
            if capability in {PRIMARY_GENERATE, INDEPENDENT_GENERATE}:
                role = 'primary' if capability == PRIMARY_GENERATE else 'independent'
                feedback_keys = {
                    PRIMARY_REVIEW if role == 'primary' else INDEPENDENT_REVIEW: role + '_code_review_sha256',
                    PRIMARY_RUN if role == 'primary' else INDEPENDENT_RUN: role + '_execution_sha256',
                    VERIFY: 'verification_sha256',
                }
                feedback = next((n for n in plan['nodes'] if n['node_id'] in node['dependencies']
                    and n['capability_id'] in feedback_keys), None)
                inputs['revision_feedback_sha256'] = (ZERO_SHA256 if feedback is None else
                    out(dependency(feedback['capability_id']), feedback_keys[feedback['capability_id']]))
                if analysis_version is None:
                    from .research_work_policy import effective
                    analysis_version = 'v3' if effective(context.store.view) else 'v1'
                if feedback is None and analysis_version in {'v2','v3'}:
                    # Both implementations need the failed comparison after
                    # the primary repair has traversed review and execution.
                    failed = self.ancestor_execution(store=store, plan=plan, node=node,
                        capabilities=(VERIFY,), required=False)
                    if (failed is not None and not out(failed, 'passed')
                            and all(inp(failed,k)==inputs[k] for k in ('collection_sha256','analysis_plan_sha256'))):
                        inputs['revision_feedback_sha256'] = out(failed,'verification_sha256')
            needed = {
                PRIMARY_REVIEW:(PRIMARY_GENERATE,'primary_implementation_sha256'),
                PRIMARY_RUN:(PRIMARY_REVIEW,'primary_code_review_sha256'),
                INDEPENDENT_REVIEW:(INDEPENDENT_GENERATE,'independent_implementation_sha256'),
                INDEPENDENT_RUN:(INDEPENDENT_REVIEW,'independent_code_review_sha256'),
                RESULT_REVIEW:(VERIFY,'verification_sha256'),
            }
            if capability in needed:
                producer,key = needed[capability]
                inputs[key] = out(ancestor(producer),key)
            if capability == VERIFY:
                for producer,key in ((PRIMARY_RUN,'primary_execution_sha256'),
                                     (INDEPENDENT_RUN,'independent_execution_sha256')):
                    inputs[key] = out(ancestor(producer),key)
            return inputs
        if capability == PAPER_COMPOSE_CAPABILITY:
            review = ancestor(RESULT_REVIEW)
            inputs = {key:inp(review,key) for key in BASE}
            inputs.update(primary_execution_sha256=out(ancestor(PRIMARY_RUN),'primary_execution_sha256'),
                verification_sha256=inp(review,'verification_sha256'),
                result_review_sha256=out(review,'result_review_sha256'),
                previous_manuscript_sha256=ZERO_SHA256, paper_review_sha256=ZERO_SHA256,
                paper_materials_sha256=ZERO_SHA256)
            if any(n['node_id'] in node['dependencies'] and n['capability_id'] == PAPER_REVIEW_CAPABILITY for n in plan['nodes']):
                paper_review = dependency(PAPER_REVIEW_CAPABILITY)
                inputs.update(previous_manuscript_sha256=inp(paper_review,'manuscript_sha256'),
                    paper_review_sha256=out(paper_review,'paper_review_sha256'),
                    paper_materials_sha256=inp(paper_review,'paper_materials_sha256'))
            return inputs
        if capability == PAPER_REVIEW_CAPABILITY:
            source = dependency(PAPER_COMPOSE_CAPABILITY)
            return {k:out(source,k) for k in ('manuscript_sha256','paper_materials_sha256')}
        if capability == PAPER_EXPORT_CAPABILITY:
            source = dependency(PAPER_REVIEW_CAPABILITY)
            return dict(manuscript_sha256=inp(source,'manuscript_sha256'),
                paper_materials_sha256=inp(source,'paper_materials_sha256'),
                paper_review_sha256=out(source,'paper_review_sha256'))
        raise ArtifactValidationError('Unsupported API research capability.')

    def revision_reduction(self, context, *, node_id, attempt_sha256, namespaces):
        self._validate_context(context)
        nodes = {n['node_id']:n for n in context.plan['nodes']}
        source = self.dependency_execution(store=context.store, plan=context.plan,
            node=nodes[node_id], capabilities=[DESIGN_REVIEW_CAPABILITY])
        changed = {'experiment_plan_sha256'}
        if namespaces & {'method','hypothesis'}:
            changed.add('method_sha256')
        if 'hypothesis' in namespaces:
            changed.add('candidate_sha256')
        source_hashes = {source['skill_invocation']['inputs'][key] for key in changed}
        from .research_impact import revision_impact
        impact = revision_impact(list(self.execution_by_node(context.store, context.plan).values()),
            nodes, source_hashes, replaced_nodes=(node_id, source['skill_invocation']['plan_node_id']),
            view=context.store.view)
        invalidated = tuple(impact['invalidated_nodes'])
        from .proposal_w06 import revision_successor_allowed
        if not revision_successor_allowed(context, nodes[node_id]):
            return CapabilityReduction(
                node_states=tuple((key, 'invalidated') for key in invalidated),
                invalidation_candidates=invalidated,
                pivot_candidate=dict(
                    pivot_kind='proposal_local_revision',
                    pivot_node_id=node_id,
                    resolution_reason_code='proposal_review_budget_exhausted',
                ),
            )
        anchor = next(n for n in nodes.values()
                      if n['capability_id'] == PROBLEM_ANCHOR_CAPABILITY and n['state'] == 'verified')
        successor = research_node(DESIGN_REVIEW_CAPABILITY,
            [anchor['node_id']], {'revision_attempt_sha256':attempt_sha256}, state='ready')
        successor['node_id'] = REVISION_CONTINUATION_PREFIX + attempt_sha256
        return CapabilityReduction(node_states=tuple((key,'invalidated') for key in invalidated),
            continuations=(successor,), invalidation_candidates=invalidated,
            pivot_candidate=dict(pivot_kind='proposal_local_revision', pivot_node_id=node_id,
                resolution_reason_code='proposal_issue_owned_suffix_replaced'))

    def _recovery_invalidation_candidates(self, nodes, *, include_node_id):
        return tuple(sorted(key for key,n in nodes.items()
            if n['state'] not in {'invalidated','superseded'}
            and (n['capability_id'] in self.capability_ids or key == include_node_id
                 or key.startswith((REQUEST_EVIDENCE_PREFIX,REOPEN_SEARCH_PREFIX)))))

    def recovery_query_reduction(self, context, *, node_id, attempt_sha256, query_plan_sha256):
        self._validate_context(context)
        validate_literature_query_plan_v2(self.workspace.read_json(query_plan_sha256))
        return CapabilityReduction(
            pivot_candidate=dict(pivot_kind='proposal_evidence_gap', pivot_node_id=node_id,
                resolution_reason_code='proposal_gap_returned_to_discovery'))

    def recovery_reinspect_reduction(self, context, *, node_id, attempt_sha256, source_dependencies):
        self._validate_context(context)
        nodes = {n['node_id']:n for n in context.plan['nodes']}
        invalidated = tuple(key for key in self._recovery_invalidation_candidates(nodes,include_node_id=None)
                            if key != node_id)
        relation = research_node(EVIDENCE_RELATION_CAPABILITY,[node_id],
            {'statement_attempt_sha256':attempt_sha256},state='ready')
        relation['node_id'] = RECOVERY_RELATION_PREFIX + attempt_sha256
        return CapabilityReduction(node_states=tuple((key,'invalidated') for key in invalidated),
            continuations=(relation,), invalidation_candidates=invalidated,
            pivot_candidate=dict(pivot_kind='proposal_evidence_gap', pivot_node_id=node_id,
                resolution_reason_code='proposal_gap_reinspected_in_w11'))

    def recovery_evidence_reduction(self, context, *, node_id, evidence_view_sha256):
        """Retire only Proposal work that consumed the replaced Evidence view."""
        self._validate_context(context)
        nodes = {n['node_id']: n for n in context.plan['nodes']}
        history = execution_history(context.store)
        prior_bindings = [
            item for item in history
            if item['skill_invocation']['capability_id'] == EVIDENCE_BIND_CAPABILITY
            and item['skill_invocation']['plan_node_id'] != node_id
            and nodes.get(item['skill_invocation']['plan_node_id'], {}).get('state') == 'verified'
            and item['skill_result']['status'] == 'completed'
        ]
        if not prior_bindings:
            return None
        targets = {
            sha
            for item in prior_bindings
            for sha in item['skill_result']['output_artifact_sha256']
        }
        if not targets:
            return None
        from .research_impact import revision_impact
        impact = revision_impact(
            history,
            nodes,
            targets,
            replaced_nodes=(node_id,),
            producer_nodes={item['skill_invocation']['plan_node_id'] for item in prior_bindings},
            view=context.store.view,
        )
        invalidated = tuple(
            key for key in impact['invalidated_nodes']
            if key != node_id and nodes[key]['capability_id'] in self.capability_ids
        )
        anchor = research_node(
            PROBLEM_ANCHOR_CAPABILITY,
            [node_id],
            {'recovery_evidence_view_sha256': evidence_view_sha256},
            state='ready',
        )
        anchor['node_id'] = 'node-proposal-recovery-anchor-' + canonical_sha256({
            'evidence_bind_node': node_id,
            'evidence_view_sha256': evidence_view_sha256,
        })
        return CapabilityReduction(
            node_states=tuple((key, 'invalidated') for key in invalidated),
            continuations=(anchor,),
            invalidation_candidates=invalidated,
            pivot_candidate=dict(
                pivot_kind='proposal_evidence_gap',
                pivot_node_id=node_id,
                resolution_reason_code='proposal_evidence_committed',
            ),
        )

    def successors(self, context, execution):
        call=execution['skill_invocation']
        capability = execution['skill_invocation']['capability_id']
        node_id = execution['skill_invocation']['plan_node_id']
        outputs = execution['skill_result']['outputs']
        edges = {
            EVIDENCE_BIND_CAPABILITY:PROBLEM_ANCHOR_CAPABILITY,
            PROBLEM_ANCHOR_CAPABILITY:HYPOTHESIS_COMPOSE_CAPABILITY,
            HYPOTHESIS_COMPOSE_CAPABILITY:HYPOTHESIS_SELECT_CAPABILITY,
            HYPOTHESIS_RIVAL_CAPABILITY:HYPOTHESIS_SELECT_CAPABILITY,
            HYPOTHESIS_SELECT_CAPABILITY:METHOD_DESIGN_CAPABILITY,
            METHOD_DESIGN_CAPABILITY:EXPERIMENT_DESIGN_CAPABILITY,
            EXPERIMENT_DESIGN_CAPABILITY:DESIGN_REVIEW_CAPABILITY,
            EXECUTION_CARD_CAPABILITY:SUBJECT_API_CAPABILITY,
            SUBJECT_API_CAPABILITY:PRIMARY_GENERATE,
            PRIMARY_GENERATE:PRIMARY_REVIEW,
            PRIMARY_REVIEW:PRIMARY_RUN,
            PRIMARY_RUN:INDEPENDENT_GENERATE,
            INDEPENDENT_GENERATE:INDEPENDENT_REVIEW,
            INDEPENDENT_REVIEW:INDEPENDENT_RUN,
            INDEPENDENT_RUN:VERIFY,
            VERIFY:RESULT_REVIEW,
            PAPER_COMPOSE_CAPABILITY:PAPER_REVIEW_CAPABILITY,
        }
        next_capability = edges.get(capability)
        from .condition_aware_proposal import effective as condition_mode
        conditioned = condition_mode(context.store.view) is not None
        if conditioned and capability == HYPOTHESIS_SELECT_CAPABILITY:
            next_capability = {'selected': METHOD_DESIGN_CAPABILITY,
                               'revise': HYPOTHESIS_COMPOSE_CAPABILITY, 'stop': None}[outputs['outcome']]
        if capability == DESIGN_REVIEW_CAPABILITY:
            if conditioned:
                return []
            ledger = validate_proposal_issue_ledger(self.workspace.read_json(outputs['ledger_sha256']))
            next_capability = EXECUTION_CARD_CAPABILITY if not any(i['status'] == 'open' for i in ledger['issues']) else None
            from .research_revision import review_consumer_request,invocation_request,_supplement_selection
            request=invocation_request(context.store.view,call['invocation_id'])
            old_experiment=(request is not None and 'consumer' in request
                and _supplement_selection(context.store.view,request,node_id) is not None
                and call['inputs']['experiment_plan_sha256']==request['consumer']['inputs']['experiment_plan_sha256'])
            if review_consumer_request(context.store.view,node_id) is not None or old_experiment:
                # A reviewed existing design is not a successfully expanded experiment.
                next_capability = None
        if capability == EXECUTION_CARD_CAPABILITY:
            from .run_control import control_config
            if control_config(context.store.view)['target'] == 'proposal-prefix':
                next_capability = None
            elif self.reusable_collection(context, execution) is not None:
                next_capability = PRIMARY_GENERATE
        if capability in {PRIMARY_REVIEW,INDEPENDENT_REVIEW} and not outputs['accepted']:
            next_capability = PRIMARY_GENERATE if capability == PRIMARY_REVIEW else INDEPENDENT_GENERATE
        if capability in {PRIMARY_RUN,INDEPENDENT_RUN,VERIFY} and not outputs['passed']:
            next_capability = PRIMARY_GENERATE if capability != INDEPENDENT_RUN else INDEPENDENT_GENERATE
        if capability == RESULT_REVIEW:
            next_capability = None if outputs['scientifically_valid'] else DESIGN_REVIEW_CAPABILITY
            from .first_result_boundary import enabled
            if enabled(context.store.view):
                next_capability = None
        if capability == PAPER_REVIEW_CAPABILITY:
            review = self.workspace.read_json(outputs['paper_review_sha256'])
            next_capability = (PAPER_EXPORT_CAPABILITY if outputs['accepted'] else
                DESIGN_REVIEW_CAPABILITY if outputs['requires_research_revision'] else
                PAPER_COMPOSE_CAPABILITY if review['verdict'] == 'revision_required' else None)
        if next_capability is None:
            return []
        node = research_node(next_capability,[node_id],outputs,state='pending')
        node['node_id'] = node['node_id'].replace('node-', 'node-proposal-',1)
        return [node]

    def reduce_execution(self, context, execution):
        self._validate_context(context)
        if execution['skill_invocation']['capability_id'] == DESIGN_REVISE_CAPABILITY:
            from .proposal_w06 import derive_round_observations
            return CapabilityReduction(
                observations=derive_round_observations(context, execution)
            )
        if execution['skill_invocation']['capability_id'] == EXECUTION_CARD_CAPABILITY:
            card = self.workspace.read_json(execution['skill_result']['outputs']['execution_card_sha256'])
            return CapabilityReduction(observations=(card['analysis_plan'],))
        if execution['skill_invocation']['capability_id'] != DESIGN_REVIEW_CAPABILITY:
            return CapabilityReduction()
        from .proposal_consumer import joint
        if joint(context.store.view):
            # The complete ledger is already a scientific output. An information
            # need is selected by Policy, not inferred from evidence cardinality.
            return CapabilityReduction()
        outputs = execution['skill_result']['outputs']
        ledger = validate_proposal_issue_ledger(self.workspace.read_json(outputs['ledger_sha256']))
        issues = [item for item in ledger['issues'] if item['status'] == 'open' and item['required_action'] == 'request_evidence']
        if not issues:
            return CapabilityReduction()
        graph_sha = self.latest_execution_output(context.store,[(EVIDENCE_GRAPH_CAPABILITY,'evidence_graph_sha256')],plan=context.plan)
        graph = validate_evidence_graph(self.workspace.read_json(graph_sha))
        view_sha = execution['skill_invocation']['inputs']['evidence_view_sha256']
        view = validate_proposal_evidence_view(self.workspace.read_json(view_sha))
        atom_id, required_relation = _proposal_gap_binding(view, issues)
        referenced = {item['artifact_sha256'] for item in view['evidence']
            if item['evidence_id'] in {e for issue in issues for e in issue['evidence_ids']}}
        if not referenced <= set(graph['accepted_relation_sha256']):
            raise ArtifactValidationError('Proposal gap does not bind the active evidence graph.')
        gap = build_evidence_gap(atom_id=atom_id,required_relation=required_relation,
            description='; '.join(sorted(item['message'] for item in issues)),
            graph_sha256=graph_sha,exhausted_query_ids=[],status='open')
        return CapabilityReduction(observations=(gap,))
