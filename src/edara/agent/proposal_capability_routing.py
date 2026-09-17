"""Capability-owned routing for the Agent-native Proposal design pack."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError

from .capability_routing import (
    CapabilityActionDraft,
    CapabilityReduction,
    CapabilityRoutingContext,
)
from .contracts import canonical_json_bytes
from .proposal_contracts import (
    ZERO_SHA256,
    validate_hypothesis_candidate,
    validate_hypothesis_review,
    validate_hypothesis_set,
    validate_method_design,
    validate_experiment_plan,
    validate_proposal_adjudication,
    validate_proposal_evidence_view,
    validate_proposal_issue_ledger,
    validate_proposal_review_budget,
    validate_proposal_revision,
)
from .proposal_skills import (
    DESIGN_REVIEW_CAPABILITY,
    DESIGN_REVISE_CAPABILITY,
    EVIDENCE_BIND_CAPABILITY,
    EXECUTION_CARD_CAPABILITY,
    EXPERIMENT_DESIGN_CAPABILITY,
    HYPOTHESIS_COMPOSE_CAPABILITY,
    HYPOTHESIS_REVISE_CAPABILITY,
    HYPOTHESIS_REVIEW_CAPABILITY,
    HYPOTHESIS_RIVAL_CAPABILITY,
    HYPOTHESIS_SELECT_CAPABILITY,
    METHOD_DESIGN_CAPABILITY,
    PACKAGE_PROJECT_CAPABILITY,
    PROPOSAL_ADJUDICATE_CAPABILITY,
    PROBLEM_ANCHOR_CAPABILITY,
    PROPOSAL_CAPABILITIES,
    PROPOSAL_EXECUTION_MODES,
)
from .experiment_resources import RESOURCE_PREPARE_CAPABILITY
from .experiment_skills import (
    CODE_GENERATE_CAPABILITY,
    IMPLEMENTATION_REVIEW_CAPABILITY,
    EXPERIMENT_RUN_CAPABILITY,
    RESULT_REVIEW_CAPABILITY,
    EVIDENCE_REQUEST_CAPABILITY,
    FEEDBACK_ACTIONS,
    EXPERIMENT_CAPABILITIES,
)
from .experiment_cycle import validate_feedback_decision, validate_implementation_review
from .exploration_basis import EXPLORATION_BIND_CAPABILITY
from .research_design import CAPABILITY as RESEARCH_BIND_CAPABILITY
from .experiment_input import ADOPT_CAPABILITY
from .experiment_qualification import DEFINITION_CAPABILITY, CHECKER_REVIEW_CAPABILITY
from .subject_api_skills import CAPABILITY as SUBJECT_API_CAPABILITY
from .paper_phase import paper_configured
from .paper_skills import (
    PAPER_CAPABILITIES,
    PAPER_COMPOSE_CAPABILITY,
    PAPER_EXPORT_CAPABILITY,
    PAPER_REVIEW_CAPABILITY,
)
from .measurement_skills import (PLAN_CAPABILITY as MEASUREMENT_PLAN, REVIEW_CAPABILITY as MEASUREMENT_REVIEW,
    CHECKER_CAPABILITY, VERIFY_CAPABILITY, CAPABILITIES as MEASUREMENT_CAPABILITIES)
from .research_capability_routing import (
    EVIDENCE_STATEMENT_CAPABILITY,
    execution_history,
    latest_output,
    research_node,
)
from .research_evidence_contracts import (
    build_evidence_gap,
    validate_evidence_gap,
    validate_evidence_graph,
    validate_evidence_relation,
    validate_evidence_statement,
    validate_literature_query_plan_v2,
)
from .research_evidence_skills import (
    ATOM_EXTRACT_CAPABILITY,
    ATOM_FOCUS_CAPABILITY,
    EVIDENCE_GRAPH_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
    FULLTEXT_ACQUIRE_CAPABILITY,
    IDENTITY_MERGE_CAPABILITY,
    PDF_PARSE_CAPABILITY,
    QUERY_PLAN_CAPABILITY,
    SEARCH_CAPABILITY,
)
from .native_routing import NativeRoutingState
from .research_workspace_v2 import ResearchArtifactReadView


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
    DEFINITION_CAPABILITY:'definition_review_sha256',
    CHECKER_REVIEW_CAPABILITY:'checker_review_sha256',
    ADOPT_CAPABILITY: 'adoption_sha256',
    MEASUREMENT_PLAN: 'measurement_plan_sha256',
    MEASUREMENT_REVIEW: 'measurement_review_sha256',
    CHECKER_CAPABILITY: 'checker_sha256',
    VERIFY_CAPABILITY: 'experiment_result_sha256',
    SUBJECT_API_CAPABILITY: 'experiment_result_sha256',
    EVIDENCE_BIND_CAPABILITY: "evidence_view_sha256",
    EXPLORATION_BIND_CAPABILITY: "evidence_view_sha256",
    RESEARCH_BIND_CAPABILITY: "evidence_view_sha256",
    PROBLEM_ANCHOR_CAPABILITY: "anchor_sha256",
    HYPOTHESIS_COMPOSE_CAPABILITY: "candidate_sha256",
    HYPOTHESIS_RIVAL_CAPABILITY: "candidate_sha256",
    HYPOTHESIS_REVISE_CAPABILITY: "candidate_sha256",
    HYPOTHESIS_REVIEW_CAPABILITY: "review_sha256",
    HYPOTHESIS_SELECT_CAPABILITY: "selected_candidate_sha256",
    METHOD_DESIGN_CAPABILITY: "method_sha256",
    EXPERIMENT_DESIGN_CAPABILITY: "experiment_plan_sha256",
    DESIGN_REVIEW_CAPABILITY: "ledger_sha256",
    DESIGN_REVISE_CAPABILITY: "revision_sha256",
    PROPOSAL_ADJUDICATE_CAPABILITY: "adjudication_sha256",
    EXECUTION_CARD_CAPABILITY: "execution_card_sha256",
    PACKAGE_PROJECT_CAPABILITY: "proposal_package_sha256",
    RESOURCE_PREPARE_CAPABILITY: "preparation_sha256",
    CODE_GENERATE_CAPABILITY: "implementation_sha256",
    IMPLEMENTATION_REVIEW_CAPABILITY: "implementation_review_sha256",
    EXPERIMENT_RUN_CAPABILITY: "experiment_result_sha256",
    RESULT_REVIEW_CAPABILITY: "result_review_sha256",
    EVIDENCE_REQUEST_CAPABILITY: "evidence_request_sha256",
    PAPER_COMPOSE_CAPABILITY: "manuscript_sha256",
    PAPER_REVIEW_CAPABILITY: "paper_review_sha256",
    PAPER_EXPORT_CAPABILITY: "paper_export_sha256",
    **{capability: "feedback_decision_sha256" for capability in FEEDBACK_ACTIONS},
}

_EXECUTION_MODES = dict(PROPOSAL_EXECUTION_MODES)
_EXECUTION_MODES.update({
    DEFINITION_CAPABILITY:'reviewer_gate',
    CHECKER_REVIEW_CAPABILITY:'reviewer_gate',
    ADOPT_CAPABILITY: 'kernel_auto',
    MEASUREMENT_PLAN: 'policy_choice',
    MEASUREMENT_REVIEW: 'reviewer_gate',
    CHECKER_CAPABILITY: 'kernel_auto',
    VERIFY_CAPABILITY: 'kernel_auto',
    SUBJECT_API_CAPABILITY: 'kernel_auto',
    EVIDENCE_BIND_CAPABILITY: "kernel_auto",
    EXPLORATION_BIND_CAPABILITY: "kernel_auto",
    RESEARCH_BIND_CAPABILITY: "kernel_auto",
    RESOURCE_PREPARE_CAPABILITY: "policy_choice",
    CODE_GENERATE_CAPABILITY: "policy_choice",
    IMPLEMENTATION_REVIEW_CAPABILITY: "reviewer_gate",
    EXPERIMENT_RUN_CAPABILITY: "kernel_auto",
    RESULT_REVIEW_CAPABILITY: "reviewer_gate",
    EVIDENCE_REQUEST_CAPABILITY: "kernel_auto",
    PAPER_COMPOSE_CAPABILITY: "kernel_auto",
    PAPER_REVIEW_CAPABILITY: "kernel_auto",
    PAPER_EXPORT_CAPABILITY: "kernel_auto",
    **{capability: "policy_choice" for capability in FEEDBACK_ACTIONS},
})

_OBLIGATION_KIND = {
    EVIDENCE_BIND_CAPABILITY: "problem_anchor_bound",
    PROBLEM_ANCHOR_CAPABILITY: "problem_anchor_bound",
    HYPOTHESIS_COMPOSE_CAPABILITY: "hypothesis_available",
    HYPOTHESIS_RIVAL_CAPABILITY: "hypothesis_available",
    HYPOTHESIS_REVISE_CAPABILITY: "hypothesis_available",
    HYPOTHESIS_REVIEW_CAPABILITY: "hypothesis_reviewed",
    HYPOTHESIS_SELECT_CAPABILITY: "hypothesis_selected",
    METHOD_DESIGN_CAPABILITY: "method_evidence_bound",
    EXPERIMENT_DESIGN_CAPABILITY: "minimum_experiment_falsifiable",
    SUBJECT_API_CAPABILITY: "model_under_test_observed",
    DESIGN_REVIEW_CAPABILITY: "proposal_review_complete",
    DESIGN_REVISE_CAPABILITY: "blocking_issues_resolved",
    PROPOSAL_ADJUDICATE_CAPABILITY: "blocking_issues_resolved",
    EXECUTION_CARD_CAPABILITY: "diagnostic_handoff_verified",
    PACKAGE_PROJECT_CAPABILITY: "diagnostic_handoff_verified",
}


def active_nodes(plan: Mapping[str, object]) -> list[dict[str, object]]:
    return [
        dict(item)
        for item in plan["nodes"]
        if item["state"] not in {"invalidated", "superseded"}
    ]


def proposal_policy_obligations(
    plan: Mapping[str, object],
) -> list[dict[str, object]]:
    obligations = []
    for node in active_nodes(plan):
        capability = str(node["capability_id"])
        if capability not in PROPOSAL_CAPABILITIES:
            continue
        if node["state"] == "verified":
            continue
        status = "blocked" if node["state"] == "failed" else "unsatisfied"
        recovery = ["satisfy_dependency"]
        if str(node["node_id"]).startswith(
            (REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX)
        ):
            recovery = [
                "request_w11_evidence",
                "reopen_search",
                "narrow_hypothesis",
                "switch_hypothesis",
                "pause",
            ]
        body = {
            "kind": _OBLIGATION_KIND.get(capability, "proposal_progress"),
            "subject_id": str(node["node_id"]),
            "status": status,
            "legal_capabilities": [capability],
            "recovery_strategies": recovery,
        }
        obligations.append(
            {
                "obligation_id": "proposal-obligation-"
                + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
                **body,
            }
        )
    return sorted(obligations, key=lambda item: str(item["obligation_id"]))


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


def measurement_retry_allowed(history, current, read):
    """Three unchanged failures on the same scientific input do not create a fourth retry."""
    capability=current['skill_invocation']['capability_id']
    attempts={e['skill_invocation']['invocation_id']:e for e in [*history,current]
        if e['skill_invocation']['capability_id']==capability and e['skill_result']['status']=='completed'}
    recent=list(attempts.values())[-3:]
    if len(recent)<3:return True
    signatures=[]
    for item in recent:
        outputs=item['skill_result']['outputs']
        if outputs.get('accepted',outputs.get('checks_passed',False)):return True
        record=read(outputs['measurement_review_sha256' if capability==MEASUREMENT_REVIEW else 'checker_sha256'])
        plan=read(record['measurement_plan_sha256'])
        issue=record['issues'] if capability==MEASUREMENT_REVIEW else [r['comparison'] for r in record['validation_runs']]
        signatures.append(canonical_json_bytes([plan['execution_card_sha256'],plan['payload'],issue]))
    return len(set(signatures))!=1


class ProposalDesignCoordinator:
    """Own Proposal obligations, legal drafts, and hash-only Skill inputs."""

    coordinator_id = "proposal-design-coordinator-v1"
    capability_ids = frozenset((*PROPOSAL_CAPABILITIES, EVIDENCE_BIND_CAPABILITY,
                                EXPLORATION_BIND_CAPABILITY, RESEARCH_BIND_CAPABILITY, RESOURCE_PREPARE_CAPABILITY,
                                *EXPERIMENT_CAPABILITIES, ADOPT_CAPABILITY, *MEASUREMENT_CAPABILITIES,
                                DEFINITION_CAPABILITY,CHECKER_REVIEW_CAPABILITY,
                                SUBJECT_API_CAPABILITY,*PAPER_CAPABILITIES))

    def __init__(self, context: CapabilityRoutingContext) -> None:
        if not isinstance(context.store, NativeRoutingState) or not isinstance(
            context.workspace, ResearchArtifactReadView
        ):
            raise ArtifactValidationError("Proposal coordinator requires a fixed native read view.")
        context.store.validate_context(context)
        self.context = context
        self.state = context.store
        self.workspace = context.workspace
        from .exploration_design import joint_exploration
        self.joint_review = joint_exploration(context.store.view)
        from .exploration_design import grouped_experiment
        self.grouped = grouped_experiment(context.store.view)
        from .exploration_design import repairable_measurements
        self.repairable = repairable_measurements(context.store.view)
        from .exploration_design import separated_qualification
        self.separated=separated_qualification(context.store.view)
        from .research_cycle import continuous_research
        self.continuous = continuous_research(context.store.view)
        self.paper_phase = paper_configured(context.store.view)

    def _validate_context(self, context: CapabilityRoutingContext) -> None:
        if context.store is not self.state or context.workspace is not self.workspace:
            raise ArtifactValidationError("Proposal coordinator belongs to another read view.")
        self.state.validate_context(context)

    def owns(self, capability_id: str) -> bool:
        return capability_id in self.capability_ids

    def derive_obligations(
        self, context: CapabilityRoutingContext
    ) -> Sequence[Mapping[str, object]]:
        self._validate_context(context)
        return proposal_policy_obligations(context.plan)

    @staticmethod
    def _safe_excerpt(value: object, *, limit: int = 240) -> str:
        text = re.sub(r"\s+", " ", str(value)).strip()
        text = re.sub(
            r"(?i)\b(api[_ -]?key|password|secret|access[_ -]?token)\b[^ ,;]*",
            "[redacted]",
            text,
        )
        text = re.sub(r"[^A-Za-z0-9 .,;:()_+\-=]", " ", text)
        return re.sub(r"\s+", " ", text).strip()[:limit]

    def _semantic_action_context(
        self, *, plan: Mapping[str, object], node: Mapping[str, object]
    ) -> str:
        try:
            inputs = self.prepare_invocation(self.context, node)
        except (ArtifactValidationError, KeyError, OSError):
            return ""
        parts: list[str] = []
        candidate_sha = inputs.get("candidate_sha256")
        if isinstance(candidate_sha, str) and candidate_sha != ZERO_SHA256:
            try:
                candidate = validate_hypothesis_candidate(
                    self.workspace.read_json(candidate_sha)
                )
                parts.append(
                    "Candidate mechanism: "
                    + self._safe_excerpt(candidate["mechanism"])
                    + "; prediction: "
                    + self._safe_excerpt(candidate["observable_prediction"])
                    + "; scope: "
                    + self._safe_excerpt(candidate["scope"])
                    + "."
                )
            except (ArtifactValidationError, OSError):
                pass
        set_sha = inputs.get("hypothesis_set_sha256")
        if isinstance(set_sha, str) and set_sha != ZERO_SHA256:
            try:
                candidates = validate_hypothesis_set(
                    self.workspace.read_json(set_sha)
                )
                parts.append(
                    f"Candidate set contains {len(candidates['candidates'])} alternatives."
                )
            except (ArtifactValidationError, OSError):
                pass
        issue_sha = inputs.get("ledger_sha256") or inputs.get(
            "hypothesis_review_sha256"
        )
        if isinstance(issue_sha, str):
            issues: Sequence[Mapping[str, object]] = ()
            try:
                try:
                    issues = validate_proposal_issue_ledger(
                        self.workspace.read_json(issue_sha)
                    )["issues"]
                except ArtifactValidationError:
                    issues = validate_hypothesis_review(
                        self.workspace.read_json(issue_sha)
                    )["issues"]
                if issues:
                    summaries = [
                        f"{item['failure_class']}: "
                        + self._safe_excerpt(item["message"], limit=160)
                        for item in issues[:3]
                    ]
                    parts.append("Open review issues: " + "; ".join(summaries) + ".")
            except (ArtifactValidationError, OSError):
                pass
        view_sha = inputs.get("evidence_view_sha256")
        if self.repairable:
            failed=inputs.get('failure_checker_sha256') or inputs.get('previous_checker_sha256')
            if failed and failed!=ZERO_SHA256:
                checker=self.workspace.read_json(failed)
                from collections import Counter
                diagnostics=[d for r in checker['validation_runs'] for d in r['comparison'].get('diagnostics',[])]
                parts.append('Checker failure classes: '+str(dict(Counter(d['kind'] for d in diagnostics)))+'.')
                examples={}
                for diagnostic in diagnostics:
                    examples.setdefault(diagnostic['kind'],diagnostic)
                parts.append('Representative observed differences: '+json.dumps(list(examples.values()),ensure_ascii=False)+'.')
                parts.append('Choose code repair, independent case re-review, or measurement revision; case references may be wrong.')
        if self.separated:
            if node['capability_id'] in {CHECKER_CAPABILITY,MEASUREMENT_REVIEW,CHECKER_REVIEW_CAPABILITY,VERIFY_CAPABILITY}:
                parts.append('This branch qualifies independent verification and conclusions; it does not block otherwise qualified raw-data collection.')
            elif node['capability_id']==EXPERIMENT_RUN_CAPABILITY:
                parts.append('Collect and preserve raw data under the accepted code qualification. The output remains pending verification until its key calculations are checked.')
            elif node['capability_id']==DEFINITION_CAPABILITY:
                parts.append('Review measurement definitions for coding and collection eligibility; reference cases are prepared in a separate branch.')
        if isinstance(view_sha, str):
            try:
                view = validate_proposal_evidence_view(
                    self.workspace.read_json(view_sha)
                )
                semantics = []
                for evidence in view["evidence"][:2]:
                    relation = validate_evidence_relation(
                        self.workspace.read_json(str(evidence["artifact_sha256"]))
                    )
                    statement = validate_evidence_statement(
                        self.workspace.read_json(str(relation["statement_sha256"]))
                    )
                    semantics.append(
                        f"{relation['relation']}: "
                        + self._safe_excerpt(statement["statement"], limit=180)
                    )
                if semantics:
                    parts.append("Evidence semantics: " + "; ".join(semantics) + ".")
            except (ArtifactValidationError, OSError, KeyError):
                pass
        return " ".join(parts)[:1500]

    def prepare_actions(
        self, context: CapabilityRoutingContext
    ) -> Sequence[CapabilityActionDraft]:
        self._validate_context(context)
        active = active_nodes(context.plan)
        recovery = [
            node
            for node in active
            if node["state"] == "ready"
            and str(node["node_id"]).startswith(
                (
                    REQUEST_EVIDENCE_PREFIX,
                    REOPEN_SEARCH_PREFIX,
                    NARROW_PREFIX,
                    SWITCH_PREFIX,
                    ACQUIRE_PREFIX,
                    HARD_BLOCK_PREFIX,
                )
            )
        ]
        if recovery:
            descriptions = {
                REQUEST_EVIDENCE_PREFIX: "Request targeted W11 evidence for the bound Proposal evidence gap.",
                REOPEN_SEARCH_PREFIX: "Reinspect already parsed full text for the bound Proposal evidence gap.",
                NARROW_PREFIX: "Revise the rejected hypothesis within its reviewed issue surface.",
                SWITCH_PREFIX: (
                    "Switch by generating a distinct evidence-bound rival hypothesis "
                    "and continue selection."
                ),
                ACQUIRE_PREFIX: (
                    "Pause with a typed acquisition continuation; the required "
                    "development asset is unavailable."
                ),
                HARD_BLOCK_PREFIX: (
                    "Pause on the independently reviewed hard blocker without "
                    "claiming Proposal completion."
                ),
            }
            drafts = []
            nodes = {str(item["node_id"]): item for item in context.plan["nodes"]}
            for node in sorted(recovery, key=lambda item: str(item["node_id"])):
                node_id = str(node["node_id"])
                prefix = next(key for key in descriptions if node_id.startswith(key))
                source = (
                    nodes.get(str(node["dependencies"][0]))
                    if len(node["dependencies"]) == 1
                    else None
                )
                executable_narrow = prefix == NARROW_PREFIX
                executable = (
                    prefix
                    in {REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX, SWITCH_PREFIX}
                    or executable_narrow
                )
                description = descriptions[prefix]
                drafts.append(
                    CapabilityActionDraft(
                        action_type="execute_skill" if executable else "pause",
                        capability_id=str(node["capability_id"]),
                        plan_node_id=node_id,
                        description=description,
                        execution_mode="policy_choice",
                    )
                )
            recovery_ids = {str(item["node_id"]) for item in recovery}
            for node in sorted(active, key=lambda item: str(item["node_id"])):
                if (
                    node["state"] != "ready"
                    or node["capability_id"] != DESIGN_REVISE_CAPABILITY
                    or str(node["node_id"]) in recovery_ids
                ):
                    continue
                semantic = self._semantic_action_context(
                    plan=context.plan, node=node
                )
                drafts.append(
                    CapabilityActionDraft(
                        action_type="execute_skill",
                        capability_id=DESIGN_REVISE_CAPABILITY,
                        plan_node_id=str(node["node_id"]),
                        description=(
                            "Revise the reviewed experimental design while preserving "
                            "the unresolved acquisition option."
                            + (f" {semantic}" if semantic else "")
                        ),
                        execution_mode="policy_choice",
                    )
                )
            return drafts

        ready = sorted(
            (
                item
                for item in active
                if item["state"] == "ready"
                and item["capability_id"] in self.capability_ids
            ),
            key=lambda item: str(item["node_id"]),
        )
        drafts = []
        for node in ready:
            semantic = self._semantic_action_context(plan=context.plan, node=node)
            drafts.append(
                CapabilityActionDraft(
                    action_type="execute_skill",
                    capability_id=str(node["capability_id"]),
                    plan_node_id=str(node["node_id"]),
                    description=(
                        "Choose this dependency-ready Proposal obligation."
                        + (f" {semantic}" if semantic else "")
                    ),
                    execution_mode=('policy_choice' if (self.joint_review and node['capability_id'] == HYPOTHESIS_REVIEW_CAPABILITY)
                                    or (self.separated and node['capability_id'] in {MEASUREMENT_REVIEW,CHECKER_CAPABILITY,EXPERIMENT_RUN_CAPABILITY})
                                    or (self.repairable and node['capability_id'] in {CHECKER_CAPABILITY,MEASUREMENT_REVIEW}
                                        and (node['capability_id']==CHECKER_CAPABILITY or any(
                                            n['node_id'] in node['dependencies'] and n['capability_id']==CHECKER_CAPABILITY for n in context.plan['nodes'])))
                                    else _EXECUTION_MODES[str(node['capability_id'])]),
                )
            )
        return drafts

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
    ) -> Mapping[str, object]:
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

    def prepare_invocation(
        self,
        context: CapabilityRoutingContext,
        node: Mapping[str, object],
    ) -> Mapping[str, object]:
        self._validate_context(context)
        capability_id = str(node["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError("Proposal coordinator does not own capability.")
        if not isinstance(context.store, NativeRoutingState) or context.head is None:
            raise ArtifactValidationError("Proposal routing context is incomplete.")
        store = context.store
        plan = context.plan

        def dependency(*capabilities: str) -> Mapping[str, object]:
            return self.dependency_execution(
                store=store, plan=plan, node=node, capabilities=capabilities
            )

        def ancestor(*capabilities: str) -> Mapping[str, object]:
            return self.ancestor_execution(
                store=store, plan=plan, node=node, capabilities=capabilities
            )

        def output(execution: Mapping[str, object], name: str) -> str:
            return str(execution["skill_result"]["outputs"][name])

        def input_value(execution: Mapping[str, object], name: str) -> str:
            return str(execution["skill_invocation"]["inputs"][name])

        def design_bundle():
            source = ancestor(EXECUTION_CARD_CAPABILITY, ADOPT_CAPABILITY)
            if source['skill_invocation']['capability_id'] == ADOPT_CAPABILITY:
                return {k: output(source,k) for k in ('execution_card_sha256','experiment_plan_sha256','method_sha256','candidate_sha256','evidence_view_sha256')}, output(source,'adoption_sha256')
            return dict(execution_card_sha256=output(source,'execution_card_sha256'),
                **{k:input_value(source,k) for k in ('experiment_plan_sha256','method_sha256','candidate_sha256','evidence_view_sha256')}), output(ancestor(DESIGN_REVIEW_CAPABILITY),'ledger_sha256')

        node_id = str(node["node_id"])
        qualification_sha=ZERO_SHA256
        if self.separated and capability_id in {MEASUREMENT_PLAN,MEASUREMENT_REVIEW,CHECKER_CAPABILITY}:
            for parent in plan['nodes']:
                if parent['node_id'] not in node['dependencies']:
                    continue
                key={CHECKER_REVIEW_CAPABILITY:'checker_review_sha256',VERIFY_CAPABILITY:'verification_sha256'}.get(parent['capability_id'])
                if key is not None:
                    qualification_sha=output(dependency(parent['capability_id']),key)
                elif capability_id==CHECKER_CAPABILITY and parent['capability_id']==MEASUREMENT_REVIEW:
                    qualification_sha=dependency(MEASUREMENT_REVIEW)['skill_invocation']['inputs'].get('qualification_issue_sha256',ZERO_SHA256)
        if capability_id == ADOPT_CAPABILITY:
            reference = context.store.view.reference('experiment_inputs','current')
            if reference is None:
                raise ArtifactValidationError('Design adoption lacks its captured input.')
            inputs = {'input_bundle_sha256':reference.sha256}
        elif capability_id == MEASUREMENT_PLAN:
            design, origin = design_bundle()
            inputs = {k:design[k] for k in ('execution_card_sha256','experiment_plan_sha256','method_sha256')}
            inputs.update(design_origin_sha256=origin,resource_preparation_sha256=output(ancestor(RESOURCE_PREPARE_CAPABILITY),'preparation_sha256'))
            try:
                previous = dependency(MEASUREMENT_REVIEW)
                inputs['previous_review_sha256'] = output(previous, 'measurement_review_sha256')
            except ArtifactValidationError:
                inputs['previous_review_sha256'] = ZERO_SHA256
            if self.repairable:
                inputs['failure_checker_sha256']=ZERO_SHA256
                try:
                    failed=dependency(CHECKER_CAPABILITY)
                    inputs['failure_checker_sha256']=output(failed,'checker_sha256')
                    inputs['previous_review_sha256']=input_value(failed,'measurement_review_sha256')
                except ArtifactValidationError:
                    pass
            if self.separated:
                inputs['previous_definition_review_sha256']=ZERO_SHA256
                try:
                    inputs['previous_definition_review_sha256']=output(dependency(DEFINITION_CAPABILITY),'definition_review_sha256')
                except ArtifactValidationError:
                    pass
        elif capability_id == DEFINITION_CAPABILITY:
            inputs=dict(measurement_plan_sha256=output(dependency(MEASUREMENT_PLAN),'measurement_plan_sha256'),
                resource_preparation_sha256=output(ancestor(RESOURCE_PREPARE_CAPABILITY),'preparation_sha256'))
        elif capability_id == MEASUREMENT_REVIEW:
            failed=None
            if self.repairable:
                try:
                    failed=dependency(CHECKER_CAPABILITY)
                except ArtifactValidationError:
                    pass
            if qualification_sha!=ZERO_SHA256:
                failed=ancestor(CHECKER_CAPABILITY)
                if output(failed,'checker_sha256')!=self.workspace.read_json(qualification_sha)['checker_sha256']:
                    raise ArtifactValidationError('Selected case issue does not bind its checker ancestor.')
            inputs = dict(measurement_plan_sha256=input_value(failed,'measurement_plan_sha256') if failed else input_value(ancestor(DEFINITION_CAPABILITY),'measurement_plan_sha256') if self.separated else output(dependency(MEASUREMENT_PLAN),'measurement_plan_sha256'),
                          resource_preparation_sha256=output(ancestor(RESOURCE_PREPARE_CAPABILITY),'preparation_sha256'))
            if self.repairable:
                inputs.update(previous_review_sha256=input_value(failed,'measurement_review_sha256') if failed else ZERO_SHA256,
                              failure_checker_sha256=output(failed,'checker_sha256') if failed else ZERO_SHA256)
            if self.separated:
                inputs['definition_review_sha256']=output(ancestor(DEFINITION_CAPABILITY),'definition_review_sha256')
        elif capability_id == CHECKER_REVIEW_CAPABILITY:
            inputs=dict(checker_sha256=output(dependency(CHECKER_CAPABILITY),'checker_sha256'),
                definition_review_sha256=output(ancestor(DEFINITION_CAPABILITY),'definition_review_sha256'))
        elif capability_id == CHECKER_CAPABILITY:
            review = ancestor(MEASUREMENT_REVIEW)
            inputs = dict(measurement_plan_sha256=input_value(review,'measurement_plan_sha256'),
                          measurement_review_sha256=output(review,'measurement_review_sha256'))
            try:
                previous = dependency(CHECKER_CAPABILITY)
                inputs['previous_checker_sha256'] = output(previous, 'checker_sha256')
            except ArtifactValidationError:
                inputs['previous_checker_sha256'] = ZERO_SHA256
                if self.repairable:
                    checked=self.workspace.read_json(inputs['measurement_review_sha256'])
                    # A source review can retain a historical failed checker as
                    # proof. It is not a pending repair operation in this run.
                    if checked['source_state_ref']['run_id']==store.view.state_ref.run_id:
                        inputs['previous_checker_sha256']=checked.get('failure_checker_sha256') or ZERO_SHA256
            inputs['previous_verification_sha256']=ZERO_SHA256
            try:
                previous=ancestor(VERIFY_CAPABILITY)
                verification=self.workspace.read_json(output(previous,'verification_sha256'))
                inputs.update(previous_verification_sha256=output(previous,'verification_sha256'),
                    previous_checker_sha256=inputs['previous_checker_sha256'] if inputs['previous_checker_sha256']!=ZERO_SHA256 else verification['checker_sha256'])
            except ArtifactValidationError:
                pass
        elif capability_id == VERIFY_CAPABILITY:
            if self.separated:
                run=dependency(EXPERIMENT_RUN_CAPABILITY)
                check=dependency(CHECKER_REVIEW_CAPABILITY)
                inputs=dict(experiment_result_sha256=output(run,'experiment_result_sha256'),
                    checker_review_sha256=output(check,'checker_review_sha256'),checker_sha256=input_value(check,'checker_sha256'))
                return inputs
            try:
                run=dependency(EXPERIMENT_RUN_CAPABILITY)
                review=ancestor(IMPLEMENTATION_REVIEW_CAPABILITY)
                original=output(run,'experiment_result_sha256')
            except ArtifactValidationError:
                review=dependency(IMPLEMENTATION_REVIEW_CAPABILITY)
                original=input_value(review,'original_result_sha256')
            inputs = dict(experiment_result_sha256=original,
                implementation_review_sha256=output(review,'implementation_review_sha256'),
                checker_sha256=input_value(review,'checker_sha256'))
        elif capability_id == RESEARCH_BIND_CAPABILITY:
            from .research_design import binding_inputs
            inputs = binding_inputs(context.store.view, node)
        elif capability_id == EVIDENCE_BIND_CAPABILITY:
            from .native_proposal_state import binding_inputs
            inputs = binding_inputs(context.store.view)
        elif capability_id == EXPLORATION_BIND_CAPABILITY:
            reference = context.store.view.reference("exploration_basis", "current")
            if reference is None:
                raise ArtifactValidationError("Exploratory Proposal lacks its imported source basis.")
            inputs = {"basis_sha256": reference.sha256}
        elif capability_id == PROBLEM_ANCHOR_CAPABILITY:
            bind = dependency(EVIDENCE_BIND_CAPABILITY, EXPLORATION_BIND_CAPABILITY, RESEARCH_BIND_CAPABILITY)
            if bind["skill_invocation"]["capability_id"] in {EXPLORATION_BIND_CAPABILITY, RESEARCH_BIND_CAPABILITY}:
                scope_sha = output(bind, "scope_sha256")
            else:
                try:
                    scope_sha = self.latest_execution_output(
                        store,
                        [("research.topic.frame", "scope_sha256")],
                        plan=plan,
                    )
                except ArtifactValidationError:
                    scopes = [
                        ref.sha256
                        for _, ref in context.store.view.references("research_artifacts")
                        if ref.object_schema in {
                            "edara.research-scope/v1",
                            "edara.research-scope/v2",
                        }
                    ]
                    if len(scopes) != 1:
                        raise
                    scope_sha = scopes[0]
            inputs = {
                "evidence_view_sha256": output(bind, "evidence_view_sha256"),
                "scope_sha256": scope_sha,
            }
        elif capability_id == HYPOTHESIS_COMPOSE_CAPABILITY:
            anchor = dependency(PROBLEM_ANCHOR_CAPABILITY)
            inputs = {
                "anchor_sha256": output(anchor, "anchor_sha256"),
                "evidence_view_sha256": input_value(
                    anchor, "evidence_view_sha256"
                ),
                "hypothesis_set_sha256": ZERO_SHA256,
            }
        elif capability_id == HYPOTHESIS_RIVAL_CAPABILITY:
            try:
                producer = dependency(
                    HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY
                )
                set_sha = output(producer, "hypothesis_set_sha256")
                anchor_sha = input_value(producer, "anchor_sha256")
                view_sha = input_value(producer, "evidence_view_sha256")
            except ArtifactValidationError:
                selection = ancestor(HYPOTHESIS_SELECT_CAPABILITY)
                anchor = ancestor(PROBLEM_ANCHOR_CAPABILITY)
                set_sha = output(selection, "selected_hypothesis_set_sha256")
                anchor_sha = output(anchor, "anchor_sha256")
                view_sha = input_value(selection, "evidence_view_sha256")
            inputs = {
                "anchor_sha256": anchor_sha,
                "evidence_view_sha256": view_sha,
                "hypothesis_set_sha256": set_sha,
            }
        elif capability_id == HYPOTHESIS_REVISE_CAPABILITY:
            review = dependency(HYPOTHESIS_REVIEW_CAPABILITY)
            selection = ancestor(HYPOTHESIS_SELECT_CAPABILITY)
            inputs = {
                "candidate_sha256": input_value(review, "candidate_sha256"),
                "evidence_view_sha256": input_value(review, "evidence_view_sha256"),
                "hypothesis_review_sha256": output(review, "review_sha256"),
                "hypothesis_set_sha256": output(
                    selection, "selected_hypothesis_set_sha256"
                ),
            }
        elif capability_id == HYPOTHESIS_SELECT_CAPABILITY:
            if node_id.startswith(REVISION_CONTINUATION_PREFIX):
                revised = self.bound_revision_artifacts(
                    head=context.head, plan=plan, node=node
                )
                candidate_sha = revised["candidate_sha256"]
                set_sha = revised.get("hypothesis_set_sha256")
                if set_sha is None:
                    raise ArtifactValidationError(
                        "Hypothesis revision continuation lacks its candidate set."
                    )
                candidate = validate_hypothesis_candidate(
                    self.workspace.read_json(candidate_sha)
                )
                view_sha = str(candidate["evidence_view_sha256"])
            else:
                producer = dependency(
                    HYPOTHESIS_COMPOSE_CAPABILITY,
                    HYPOTHESIS_RIVAL_CAPABILITY,
                    HYPOTHESIS_REVISE_CAPABILITY,
                )
                candidate_sha = output(producer, "candidate_sha256")
                set_sha = output(producer, "hypothesis_set_sha256")
                view_sha = input_value(producer, "evidence_view_sha256")
            inputs = {
                "candidate_sha256": candidate_sha,
                "evidence_view_sha256": view_sha,
                "hypothesis_set_sha256": set_sha,
            }
        elif capability_id == HYPOTHESIS_REVIEW_CAPABILITY:
            selection = dependency(HYPOTHESIS_SELECT_CAPABILITY)
            inputs = {
                "candidate_sha256": output(selection, "selected_candidate_sha256"),
                "evidence_view_sha256": input_value(
                    selection, "evidence_view_sha256"
                ),
            }
        elif capability_id == METHOD_DESIGN_CAPABILITY:
            selection = ancestor(HYPOTHESIS_SELECT_CAPABILITY)
            if self.joint_review:
                inputs = {
                    'candidate_sha256': output(selection, 'selected_candidate_sha256'),
                    'evidence_view_sha256': input_value(selection, 'evidence_view_sha256'),
                    'hypothesis_set_sha256': output(selection, 'selected_hypothesis_set_sha256'),
                }
            else:
                review = dependency(HYPOTHESIS_REVIEW_CAPABILITY)
                inputs = {
                "candidate_sha256": input_value(review, "candidate_sha256"),
                "evidence_view_sha256": input_value(
                    review, "evidence_view_sha256"
                ),
                "hypothesis_review_sha256": output(review, "review_sha256"),
                "hypothesis_set_sha256": output(
                    selection, "selected_hypothesis_set_sha256"
                ),
            }
        elif capability_id == EXPERIMENT_DESIGN_CAPABILITY:
            feedback_sha = ZERO_SHA256
            definition_review_sha = ZERO_SHA256
            measurement_review_sha = ZERO_SHA256
            implementation_review_sha = ZERO_SHA256
            resource_sha = ZERO_SHA256
            try:
                method = dependency(METHOD_DESIGN_CAPABILITY)
                scientific_inputs = {
                    "candidate_sha256": input_value(method, "candidate_sha256"),
                    "evidence_view_sha256": input_value(method, "evidence_view_sha256"),
                    "method_sha256": output(method, "method_sha256"),
                }
            except ArtifactValidationError:
                try:
                    feedback = dependency(*FEEDBACK_ACTIONS)
                    feedback_sha = output(feedback, "feedback_decision_sha256")
                except ArtifactValidationError:
                    if self.separated and any(n['node_id'] in node['dependencies'] and n['capability_id']==DEFINITION_CAPABILITY for n in plan['nodes']):
                        definition_review_sha=output(dependency(DEFINITION_CAPABILITY),'definition_review_sha256')
                    elif self.grouped and any(n['node_id'] in node['dependencies'] and n['capability_id']==MEASUREMENT_REVIEW for n in plan['nodes']):
                        measurement_review_sha=output(dependency(MEASUREMENT_REVIEW),'measurement_review_sha256')
                    elif self.joint_review and any(n['node_id'] in node['dependencies'] and n['capability_id'] == RESOURCE_PREPARE_CAPABILITY for n in plan['nodes']):
                        resource_sha = output(dependency(RESOURCE_PREPARE_CAPABILITY), 'preparation_sha256')
                    else:
                        implementation_review = dependency(IMPLEMENTATION_REVIEW_CAPABILITY)
                        implementation_review_sha = output(
                            implementation_review, "implementation_review_sha256"
                        )
                design,_=design_bundle()
                scientific_inputs = {key: design[key] for key in (
                    "candidate_sha256", "evidence_view_sha256", "method_sha256")}
            inputs = {
                **scientific_inputs,
                "feedback_decision_sha256": feedback_sha,
                "implementation_review_sha256": implementation_review_sha,
                **({'resource_preparation_sha256': resource_sha} if self.joint_review else {}),
                **({'measurement_review_sha256':measurement_review_sha} if self.grouped else {}),
                **({'definition_review_sha256':definition_review_sha} if self.separated else {}),
            }
        elif capability_id == DESIGN_REVIEW_CAPABILITY:
            try:
                previous_review_budget_sha = self.latest_execution_output(
                    store,
                    [(DESIGN_REVIEW_CAPABILITY, "review_budget_sha256")],
                )
            except ArtifactValidationError:
                previous_review_budget_sha = ZERO_SHA256
            try:
                hypothesis_review_sha = self.latest_execution_output(
                    store,
                    [(HYPOTHESIS_REVIEW_CAPABILITY, "review_sha256")],
                )
            except ArtifactValidationError:
                hypothesis_review_sha = ZERO_SHA256
            if node_id.startswith(REVISION_CONTINUATION_PREFIX):
                revised = self.bound_revision_artifacts(
                    head=context.head, plan=plan, node=node
                )
                candidate_sha = revised["candidate_sha256"]
                view_sha = str(self.workspace.read_json(candidate_sha)['evidence_view_sha256'])
                experiment_sha = revised["experiment_plan_sha256"]
                method_sha = revised["method_sha256"]
            else:
                experiment = dependency(EXPERIMENT_DESIGN_CAPABILITY)
                candidate_sha = input_value(experiment, "candidate_sha256")
                view_sha = input_value(experiment, "evidence_view_sha256")
                experiment_sha = output(experiment, "experiment_plan_sha256")
                method_sha = input_value(experiment, "method_sha256")
            inputs = {
                "candidate_sha256": candidate_sha,
                "evidence_view_sha256": view_sha,
                "experiment_plan_sha256": experiment_sha,
                "hypothesis_review_sha256": hypothesis_review_sha,
                "method_sha256": method_sha,
                "previous_review_budget_sha256": previous_review_budget_sha,
            }
        elif capability_id == DESIGN_REVISE_CAPABILITY:
            review = dependency(DESIGN_REVIEW_CAPABILITY)
            inputs = {
                "candidate_sha256": input_value(review, "candidate_sha256"),
                "evidence_view_sha256": input_value(review, "evidence_view_sha256"),
                "experiment_plan_sha256": input_value(
                    review, "experiment_plan_sha256"
                ),
                "ledger_sha256": output(review, "ledger_sha256"),
                "method_sha256": input_value(review, "method_sha256"),
                "strategy_code": (
                    0 if "narrow" in node_id else (1 if "method" in node_id else 2)
                ),
            }
        elif capability_id == PROPOSAL_ADJUDICATE_CAPABILITY:
            review = dependency(DESIGN_REVIEW_CAPABILITY)
            inputs = {
                "candidate_sha256": self.latest_execution_output(
                    store,
                    [
                        (HYPOTHESIS_SELECT_CAPABILITY, "selected_candidate_sha256"),
                        (HYPOTHESIS_COMPOSE_CAPABILITY, "candidate_sha256"),
                        (HYPOTHESIS_RIVAL_CAPABILITY, "candidate_sha256"),
                    ],
                    plan=plan,
                ),
                "method_sha256": self.latest_execution_output(
                    store, [(METHOD_DESIGN_CAPABILITY, "method_sha256")], plan=plan
                ),
                "experiment_plan_sha256": self.latest_execution_output(
                    store,
                    [(EXPERIMENT_DESIGN_CAPABILITY, "experiment_plan_sha256")],
                    plan=plan,
                ),
                "ledger_sha256": output(review, "ledger_sha256"),
                "review_budget_sha256": output(
                    review, "review_budget_sha256"
                ),
                "evidence_view_sha256": self.latest_execution_output(
                    store,
                    [
                        (EVIDENCE_BIND_CAPABILITY, "evidence_view_sha256"),
                        (EXPLORATION_BIND_CAPABILITY, "evidence_view_sha256"),
                        (RESEARCH_BIND_CAPABILITY, "evidence_view_sha256"),
                    ],
                    plan=plan,
                ),
            }
        elif capability_id == EXECUTION_CARD_CAPABILITY:
            try:
                review = dependency(DESIGN_REVIEW_CAPABILITY)
            except ArtifactValidationError:
                adjudication = dependency(PROPOSAL_ADJUDICATE_CAPABILITY)
                inputs = {
                    "candidate_sha256": self.latest_execution_output(
                        store,
                        [
                            (HYPOTHESIS_SELECT_CAPABILITY, "selected_candidate_sha256"),
                            (HYPOTHESIS_COMPOSE_CAPABILITY, "candidate_sha256"),
                            (HYPOTHESIS_RIVAL_CAPABILITY, "candidate_sha256"),
                        ],
                        plan=plan,
                    ),
                    "evidence_view_sha256": self.latest_execution_output(
                        store,
                        [
                            (EVIDENCE_BIND_CAPABILITY, "evidence_view_sha256"),
                            (EXPLORATION_BIND_CAPABILITY, "evidence_view_sha256"),
                            (RESEARCH_BIND_CAPABILITY, "evidence_view_sha256"),
                        ],
                        plan=plan,
                    ),
                    "experiment_plan_sha256": output(
                        adjudication, "diagnostic_experiment_sha256"
                    ),
                    "method_sha256": self.latest_execution_output(
                        store,
                        [(METHOD_DESIGN_CAPABILITY, "method_sha256")],
                        plan=plan,
                    ),
                }
            else:
                inputs = {
                    "candidate_sha256": input_value(review, "candidate_sha256"),
                    "evidence_view_sha256": input_value(review, "evidence_view_sha256"),
                    "experiment_plan_sha256": input_value(
                        review, "experiment_plan_sha256"
                    ),
                    "method_sha256": input_value(review, "method_sha256"),
                }
        elif capability_id == SUBJECT_API_CAPABILITY:
            card = dependency(EXECUTION_CARD_CAPABILITY)
            inputs = {
                "execution_card_sha256": output(card, "execution_card_sha256"),
            }
        elif capability_id == PACKAGE_PROJECT_CAPABILITY:
            card = dependency(EXECUTION_CARD_CAPABILITY)
            review = ancestor(DESIGN_REVIEW_CAPABILITY)
            anchor = ancestor(PROBLEM_ANCHOR_CAPABILITY)
            inputs = {
                "anchor_sha256": output(anchor, "anchor_sha256"),
                "candidate_sha256": input_value(card, "candidate_sha256"),
                "design_ledger_sha256": output(review, "ledger_sha256"),
                "evidence_view_sha256": input_value(card, "evidence_view_sha256"),
                "execution_card_sha256": output(card, "execution_card_sha256"),
                "experiment_plan_sha256": input_value(
                    card, "experiment_plan_sha256"
                ),
                "method_sha256": input_value(card, "method_sha256"),
            }
            if not self.joint_review:
                hypothesis_review = ancestor(HYPOTHESIS_REVIEW_CAPABILITY)
                selection = ancestor(HYPOTHESIS_SELECT_CAPABILITY)
                inputs.update(hypothesis_review_sha256=output(hypothesis_review, 'review_sha256'),
                              hypothesis_set_sha256=output(selection, 'selected_hypothesis_set_sha256'))
        elif capability_id == RESOURCE_PREPARE_CAPABILITY:
            design, _ = design_bundle()
            inputs = {"execution_card_sha256": design['execution_card_sha256']}
        elif capability_id == CODE_GENERATE_CAPABILITY:
            feedback_sha = ZERO_SHA256
            try:
                resources = dependency(RESOURCE_PREPARE_CAPABILITY)
            except ArtifactValidationError:
                # A code-only revision follows an implementation review, so
                # the unchanged resource receipt is an ancestor.
                resources = ancestor(RESOURCE_PREPARE_CAPABILITY)
                try:
                    feedback = dependency(*FEEDBACK_ACTIONS)
                    feedback_sha = output(feedback, "feedback_decision_sha256")
                except ArtifactValidationError:
                    pass
            design, _ = design_bundle()
            inputs = {
                "execution_card_sha256": design['execution_card_sha256'],
                # Linked revisions replace these artifacts atomically without
                # re-executing the original method/experiment design nodes.
                "experiment_plan_sha256": design['experiment_plan_sha256'],
                "method_sha256": design['method_sha256'],
                "resource_preparation_sha256": output(resources, "preparation_sha256"),
                "feedback_decision_sha256": feedback_sha,
            }
            if self.grouped:
                checked = ancestor(DEFINITION_CAPABILITY) if self.separated else ancestor(MEASUREMENT_REVIEW) if self.repairable else ancestor(CHECKER_CAPABILITY)
                implementation_issue=ZERO_SHA256
                try:
                    implementation_issue=output(dependency(IMPLEMENTATION_REVIEW_CAPABILITY),'implementation_review_sha256')
                except ArtifactValidationError:
                    pass
                inputs.update(measurement_plan_sha256=input_value(checked,'measurement_plan_sha256'),implementation_issue_sha256=implementation_issue)
                if self.separated:
                    inputs['definition_review_sha256']=output(checked,'definition_review_sha256')
                else:
                    inputs['measurement_review_sha256']=output(checked,'measurement_review_sha256') if self.repairable else input_value(checked,'measurement_review_sha256')
                if not self.repairable:
                    inputs['checker_sha256']=output(checked,'checker_sha256')
                else:
                    inputs['previous_implementation_sha256']=ZERO_SHA256
                    # The current plan's producing invocation binds its actual predecessor.
                    producer=ancestor(MEASUREMENT_PLAN)
                    previous_review=input_value(producer,'previous_review_sha256')
                    if previous_review!=ZERO_SHA256:
                        previous_plan=self.workspace.read_json(previous_review)['measurement_plan_sha256']
                        if previous_plan!=inputs['measurement_plan_sha256']:
                            for prior in reversed(execution_history(store)):
                                invocation=prior['skill_invocation']
                                if (invocation['capability_id']==CODE_GENERATE_CAPABILITY
                                        and prior['skill_result']['status']=='completed'
                                        and invocation['inputs'].get('measurement_plan_sha256')==previous_plan
                                        and all(invocation['inputs'].get(k)==inputs[k] for k in (
                                            'execution_card_sha256','experiment_plan_sha256','method_sha256','resource_preparation_sha256'))):
                                    inputs['previous_implementation_sha256']=output(prior,'implementation_sha256')
                                    break
        elif capability_id == IMPLEMENTATION_REVIEW_CAPABILITY:
            implementation = ancestor(CODE_GENERATE_CAPABILITY)
            design, _ = design_bundle()
            inputs = {
                "execution_card_sha256": design['execution_card_sha256'],
                "experiment_plan_sha256": design['experiment_plan_sha256'],
                "implementation_sha256": output(implementation, "implementation_sha256"),
                "method_sha256": design['method_sha256'],
            }
            if self.separated:
                inputs['definition_review_sha256']=input_value(implementation,'definition_review_sha256')
            elif self.grouped:
                checker=ancestor(CHECKER_CAPABILITY)
                original=ZERO_SHA256
                try:
                    verification=ancestor(VERIFY_CAPABILITY)
                    original=input_value(verification,'experiment_result_sha256')
                except ArtifactValidationError:
                    pass
                inputs.update(checker_sha256=output(checker,'checker_sha256'),original_result_sha256=original)
        elif capability_id == EXPERIMENT_RUN_CAPABILITY:
            review = dependency(IMPLEMENTATION_REVIEW_CAPABILITY)
            implementation = ancestor(CODE_GENERATE_CAPABILITY)
            design, _ = design_bundle()
            inputs = {
                "execution_card_sha256": design['execution_card_sha256'],
                "implementation_sha256": output(implementation, "implementation_sha256"),
                "implementation_review_sha256": output(review, "implementation_review_sha256"),
            }
        elif capability_id == RESULT_REVIEW_CAPABILITY:
            try:
                run = dependency(VERIFY_CAPABILITY if self.grouped else EXPERIMENT_RUN_CAPABILITY)
            except ArtifactValidationError:
                run = dependency(SUBJECT_API_CAPABILITY)
            design, _ = design_bundle()
            inputs = {
                "execution_card_sha256": design['execution_card_sha256'],
                "experiment_result_sha256": output(run, "experiment_result_sha256"),
            }
        elif capability_id in FEEDBACK_ACTIONS:
            review = dependency(RESULT_REVIEW_CAPABILITY)
            inputs = {"result_review_sha256": output(review, "result_review_sha256")}
        elif capability_id == EVIDENCE_REQUEST_CAPABILITY:
            feedback = dependency(*FEEDBACK_ACTIONS)
            inputs = {"feedback_decision_sha256": output(feedback, "feedback_decision_sha256")}
        elif capability_id == PAPER_COMPOSE_CAPABILITY:
            if any(parent["capability_id"] == PAPER_REVIEW_CAPABILITY
                   for parent in plan["nodes"] if parent["node_id"] in node["dependencies"]):
                review = dependency(PAPER_REVIEW_CAPABILITY)
                inputs = {
                    "adjudication_sha256": ZERO_SHA256,
                    "feedback_decision_sha256": ZERO_SHA256,
                    "previous_manuscript_sha256": input_value(review, "manuscript_sha256"),
                    "paper_review_sha256": output(review, "paper_review_sha256"),
                    "paper_materials_sha256": input_value(review, "paper_materials_sha256"),
                }
            else:
                try:
                    feedback = dependency(*FEEDBACK_ACTIONS)
                except ArtifactValidationError:
                    adjudication = dependency(PROPOSAL_ADJUDICATE_CAPABILITY)
                    inputs = {
                        "adjudication_sha256": output(
                            adjudication, "adjudication_sha256"
                        ),
                        "feedback_decision_sha256": ZERO_SHA256,
                        "previous_manuscript_sha256": ZERO_SHA256,
                        "paper_review_sha256": ZERO_SHA256,
                        "paper_materials_sha256": ZERO_SHA256,
                    }
                else:
                    inputs = {
                        "adjudication_sha256": ZERO_SHA256,
                        "feedback_decision_sha256": output(
                            feedback, "feedback_decision_sha256"
                        ),
                        "previous_manuscript_sha256": ZERO_SHA256,
                        "paper_review_sha256": ZERO_SHA256,
                        "paper_materials_sha256": ZERO_SHA256,
                    }
        elif capability_id == PAPER_REVIEW_CAPABILITY:
            compose = dependency(PAPER_COMPOSE_CAPABILITY)
            inputs = {
                "manuscript_sha256": output(compose, "manuscript_sha256"),
                "paper_materials_sha256": output(compose, "paper_materials_sha256"),
            }
        elif capability_id == PAPER_EXPORT_CAPABILITY:
            review = dependency(PAPER_REVIEW_CAPABILITY)
            inputs = {
                "manuscript_sha256": input_value(review, "manuscript_sha256"),
                "paper_materials_sha256": input_value(review, "paper_materials_sha256"),
                "paper_review_sha256": output(review, "paper_review_sha256"),
            }
        else:  # pragma: no cover
            raise ArtifactValidationError("Proposal capability is unsupported.")
        if self.separated and capability_id in {MEASUREMENT_PLAN,MEASUREMENT_REVIEW,CHECKER_CAPABILITY}:
            inputs['qualification_issue_sha256']=qualification_sha
            if qualification_sha!=ZERO_SHA256:
                problem=self.workspace.read_json(qualification_sha)
                checker=self.workspace.read_json(problem['checker_sha256'])
                if capability_id==MEASUREMENT_PLAN:
                    inputs.update(failure_checker_sha256=problem['checker_sha256'],
                        previous_review_sha256=checker['measurement_review_sha256'])
                elif capability_id==CHECKER_CAPABILITY:
                    inputs['previous_checker_sha256']=problem['checker_sha256']
        return inputs

    def revision_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        attempt_sha256: str,
        namespaces: set[str],
    ) -> CapabilityReduction:
        """Own the Proposal suffix selected by one sparse issue-bound revision."""
        self._validate_context(context)

        if self.joint_review:
            suffix = {METHOD_DESIGN_CAPABILITY, EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVIEW_CAPABILITY,
                      DESIGN_REVISE_CAPABILITY, EXECUTION_CARD_CAPABILITY, PACKAGE_PROJECT_CAPABILITY,
                      RESOURCE_PREPARE_CAPABILITY, *EXPERIMENT_CAPABILITIES, *MEASUREMENT_CAPABILITIES,
                      DEFINITION_CAPABILITY,CHECKER_REVIEW_CAPABILITY}
            next_capability = DESIGN_REVIEW_CAPABILITY
            preserved_capability = PROBLEM_ANCHOR_CAPABILITY
        elif "hypothesis" in namespaces:
            suffix = {
                HYPOTHESIS_REVIEW_CAPABILITY,
                HYPOTHESIS_SELECT_CAPABILITY,
                METHOD_DESIGN_CAPABILITY,
                EXPERIMENT_DESIGN_CAPABILITY,
                DESIGN_REVIEW_CAPABILITY,
                DESIGN_REVISE_CAPABILITY,
                EXECUTION_CARD_CAPABILITY,
                PACKAGE_PROJECT_CAPABILITY,
            }
            next_capability = HYPOTHESIS_SELECT_CAPABILITY
            preserved_capability = PROBLEM_ANCHOR_CAPABILITY
        elif "method" in namespaces:
            suffix = {
                METHOD_DESIGN_CAPABILITY,
                EXPERIMENT_DESIGN_CAPABILITY,
                DESIGN_REVIEW_CAPABILITY,
                DESIGN_REVISE_CAPABILITY,
                EXECUTION_CARD_CAPABILITY,
                PACKAGE_PROJECT_CAPABILITY,
            }
            next_capability = DESIGN_REVIEW_CAPABILITY
            preserved_capability = HYPOTHESIS_REVIEW_CAPABILITY
        else:
            suffix = {
                EXPERIMENT_DESIGN_CAPABILITY,
                DESIGN_REVIEW_CAPABILITY,
                DESIGN_REVISE_CAPABILITY,
                EXECUTION_CARD_CAPABILITY,
                PACKAGE_PROJECT_CAPABILITY,
            }
            next_capability = DESIGN_REVIEW_CAPABILITY
            preserved_capability = HYPOTHESIS_REVIEW_CAPABILITY
        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        invalidated = tuple(
            sorted(
                candidate_id
                for candidate_id, candidate in nodes.items()
                if candidate["state"] not in {"invalidated", "superseded"}
                and (
                    candidate["capability_id"] in suffix
                    or candidate_id == node_id
                )
            )
        )
        preserved = next(
            item
            for item in nodes.values()
            if item["state"] == "verified"
            and item["capability_id"] == preserved_capability
        )
        successor = research_node(
            next_capability,
            [str(preserved["node_id"])],
            {"revision_attempt_sha256": attempt_sha256},
            state="ready",
        )
        successor["node_id"] = f"{REVISION_CONTINUATION_PREFIX}{attempt_sha256}"
        return CapabilityReduction(
            node_states=tuple((item, "invalidated") for item in invalidated),
            continuations=(successor,),
            invalidation_candidates=invalidated,
            pivot_candidate={
                "pivot_kind": "proposal_local_revision",
                "pivot_node_id": node_id,
                "resolution_reason_code": "proposal_issue_owned_suffix_replaced",
            },
        )

    @staticmethod
    def _recovery_invalidation_candidates(
        nodes: Mapping[str, Mapping[str, object]], *, include_node_id: str | None
    ) -> tuple[str, ...]:
        prefixes = (
            REQUEST_EVIDENCE_PREFIX,
            REOPEN_SEARCH_PREFIX,
            NARROW_PREFIX,
            SWITCH_PREFIX,
            ACQUIRE_PREFIX,
            HARD_BLOCK_PREFIX,
        )
        return tuple(
            sorted(
                candidate_id
                for candidate_id, candidate in nodes.items()
                if candidate["state"] not in {"invalidated", "superseded"}
                and (
                    candidate["capability_id"] in {*PROPOSAL_CAPABILITIES, EVIDENCE_BIND_CAPABILITY}
                    or candidate_id.startswith(prefixes)
                    or candidate_id == include_node_id
                )
            )
        )

    def recovery_query_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        attempt_sha256: str,
        query_plan_sha256: str,
    ) -> CapabilityReduction:
        """Own the Proposal-gap return route through discovery and identity merge."""
        self._validate_context(context)

        if not isinstance(context.store, NativeRoutingState):
            raise ArtifactValidationError("Proposal recovery store is unavailable.")
        plan = validate_literature_query_plan_v2(
            self.workspace.read_json(query_plan_sha256)
        )
        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        invalidated = self._recovery_invalidation_candidates(
            nodes, include_node_id=node_id
        )
        focus = next(
            item
            for item in nodes.values()
            if item["capability_id"] == ATOM_FOCUS_CAPABILITY
            and item["state"] == "verified"
        )
        continuations: list[Mapping[str, object]] = []
        searches: list[str] = []
        for index, query in enumerate(plan["queries"]):
            item = research_node(
                SEARCH_CAPABILITY,
                [str(focus["node_id"])],
                {
                    "query_id": query["query_id"],
                    "proposal_gap": True,
                    "query_index": index,
                },
                state="ready",
            )
            item["node_id"] = f"{RECOVERY_SEARCH_PREFIX}{attempt_sha256}-q{index}"
            continuations.append(item)
            searches.append(str(item["node_id"]))
        active_verified = {
            str(item["node_id"]): item
            for item in nodes.values()
            if item["state"] == "verified"
        }
        active_merges = [
            str(execution["skill_invocation"]["plan_node_id"])
            for execution in execution_history(context.store)
            if execution["skill_invocation"]["capability_id"]
            == IDENTITY_MERGE_CAPABILITY
            and str(execution["skill_invocation"]["plan_node_id"])
            in active_verified
        ]
        sources = (
            [active_merges[-1], *searches]
            if active_merges
            else [
                *sorted(
                    key
                    for key, item in active_verified.items()
                    if item["capability_id"] == SEARCH_CAPABILITY
                ),
                *searches,
            ]
        )
        if len(sources) < 2:
            raise ArtifactValidationError(
                "Proposal recovery query leaves too few W11 sources to merge."
            )
        merged_source = sources[0]
        for ordinal, source in enumerate(sources[1:], 1):
            item = research_node(
                IDENTITY_MERGE_CAPABILITY,
                [merged_source, source],
                {"query_plan": plan["query_plan_id"], "ordinal": ordinal},
            )
            continuations.append(item)
            merged_source = str(item["node_id"])
        return CapabilityReduction(
            node_states=tuple((item, "invalidated") for item in invalidated),
            continuations=tuple(continuations),
            invalidation_candidates=invalidated,
            pivot_candidate={
                "pivot_kind": "proposal_evidence_gap",
                "pivot_node_id": node_id,
                "resolution_reason_code": "proposal_gap_returned_to_w11",
            },
        )

    def recovery_reinspect_reduction(
        self,
        context: CapabilityRoutingContext,
        *,
        node_id: str,
        attempt_sha256: str,
        source_dependencies: Sequence[str],
    ) -> CapabilityReduction:
        """Own the Proposal-gap route that reuses an already parsed corpus."""
        self._validate_context(context)

        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        invalidated = tuple(n for n in self._recovery_invalidation_candidates(
            nodes, include_node_id=None) if n != node_id)
        relation = research_node(
            EVIDENCE_RELATION_CAPABILITY,
            [node_id],
            {"statement_attempt_sha256": attempt_sha256},
            state="ready",
        )
        relation["node_id"] = f"{RECOVERY_RELATION_PREFIX}{attempt_sha256}"
        return CapabilityReduction(
            node_states=tuple((item, "invalidated") for item in invalidated),
            continuations=(relation,),
            invalidation_candidates=invalidated,
            pivot_candidate={
                "pivot_kind": "proposal_evidence_gap",
                "pivot_node_id": node_id,
                "resolution_reason_code": "proposal_gap_reinspected_in_w11",
            },
        )

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction:
        self._validate_context(context)
        capability_id = str(execution["skill_invocation"]["capability_id"])
        if not self.owns(capability_id):
            raise ArtifactValidationError(
                f"Proposal coordinator cannot reduce {capability_id}."
            )
        if (
            not isinstance(context.store, NativeRoutingState)
            or context.head is None
            or context.workspace is None
        ):
            raise ArtifactValidationError("Proposal reduction context is incomplete.")
        outputs = execution["skill_result"]["outputs"]
        node_id = str(execution["skill_invocation"]["plan_node_id"])
        nodes = {str(item["node_id"]): dict(item) for item in context.plan["nodes"]}
        continuations: list[Mapping[str, object]] = []
        node_states: list[tuple[str, str]] = []
        observations: list[Mapping[str, object]] = []

        if self.continuous and capability_id in {RESOURCE_PREPARE_CAPABILITY, EXPERIMENT_DESIGN_CAPABILITY}:
            # A retry or redesign consumes only the alternatives for this
            # failed preparation. Other resource/design branches stay intact.
            parents = set(nodes[node_id]['dependencies'])
            resource_parents = {p for p in parents if nodes[p]['capability_id'] == RESOURCE_PREPARE_CAPABILITY}
            for sibling in nodes.values():
                if (sibling['node_id'] != node_id and sibling['state'] == 'ready'
                        and sibling['capability_id'] in {RESOURCE_PREPARE_CAPABILITY, EXPERIMENT_DESIGN_CAPABILITY}
                        and resource_parents.intersection(sibling['dependencies'])):
                    node_states.append((sibling['node_id'], 'superseded'))

        def add(
            capability: str,
            dependencies: Sequence[str],
            qualifier: object,
            *,
            state: str = "pending",
            prefix: str | None = None,
        ) -> str:
            item = research_node(
                capability, dependencies, qualifier, state=state
            )
            if prefix is not None:
                item["node_id"] = prefix + hashlib.sha256(
                    canonical_json_bytes(qualifier)
                ).hexdigest()
            continuations.append(item)
            return str(item["node_id"])

        def reduce_collection_choice():
            """Reduce the current qualifications; Policy chooses among the ready branches."""
            from .measurement_revision import checker_repair_allowed
            history=list(self.execution_by_node(context.store,context.plan).values())
            history=[e for e in history if e['skill_invocation']['plan_node_id']!=node_id]+[execution]
            done=[e for e in history if e['skill_result']['status']=='completed'
                  and (e['skill_invocation']['plan_node_id']==node_id
                       or nodes[e['skill_invocation']['plan_node_id']]['state']=='verified')]
            def cap(e):return e['skill_invocation']['capability_id']
            def nid(e):return e['skill_invocation']['plan_node_id']
            def out(e,key):return e['skill_result']['outputs'][key]
            def read(sha):return self.workspace.read_json(sha)
            def plan_of(e):
                inputs=e['skill_invocation']['inputs']
                if cap(e)==MEASUREMENT_PLAN:return out(e,'measurement_plan_sha256')
                if 'measurement_plan_sha256' in inputs:return inputs['measurement_plan_sha256']
                if cap(e)==CHECKER_REVIEW_CAPABILITY:return read(inputs['checker_sha256'])['measurement_plan_sha256']
                if cap(e) in {IMPLEMENTATION_REVIEW_CAPABILITY,EXPERIMENT_RUN_CAPABILITY}:
                    return read(inputs['implementation_sha256'])['measurement_plan_sha256']
                if cap(e)==VERIFY_CAPABILITY:return read(inputs['experiment_result_sha256'])['measurement_plan_sha256']
                return None
            plan_sha=plan_of(execution)
            scoped=[e for e in done if plan_of(e)==plan_sha]
            replaced_cases={e['skill_invocation']['inputs'].get('previous_review_sha256')
                for e in scoped if cap(e)==MEASUREMENT_REVIEW}
            replaced_checkers={e['skill_invocation']['inputs'].get('previous_checker_sha256')
                for e in scoped if cap(e)==CHECKER_CAPABILITY}
            retired_roots=set()
            replacement_nodes={nid(e) for e in scoped
                if cap(e)==MEASUREMENT_REVIEW and out(e,'measurement_review_sha256') not in replaced_cases
                or cap(e)==CHECKER_CAPABILITY and out(e,'checker_sha256') not in replaced_checkers}
            if capability_id==MEASUREMENT_PLAN:
                inputs=execution['skill_invocation']['inputs']
                previous_refs=[inputs.get(k) for k in ('previous_review_sha256','previous_definition_review_sha256')]
                prior_plans={read(sha)['measurement_plan_sha256'] for sha in previous_refs if sha and sha!=ZERO_SHA256}
                prior_plans.discard(plan_sha)
                retired_roots.update(nid(e) for e in done if cap(e)==MEASUREMENT_PLAN and plan_of(e) in prior_plans)
                replacement_nodes.add(node_id)
            retired_roots.update(nid(e) for e in scoped if cap(e)==MEASUREMENT_REVIEW
                and out(e,'measurement_review_sha256') in replaced_cases)
            retired_roots.update(nid(e) for e in scoped if cap(e)==CHECKER_CAPABILITY
                and out(e,'checker_sha256') in replaced_checkers)
            retired=set(retired_roots)
            while True:
                descendants={n['node_id'] for n in nodes.values()
                    if n['node_id'] not in replacement_nodes and set(n['dependencies']) & retired}
                if descendants<=retired:
                    break
                retired.update(descendants)
            for old in retired-{node_id}:
                if nodes[old]['state'] in {'ready','pending'}:
                    node_states.append((old,'superseded'))
            def add_once(capability,dependencies,materials):
                if not any(n['capability_id']==capability and n['state'] not in {'superseded','invalidated'}
                           and set(n['dependencies'])==set(dependencies) for n in nodes.values()):
                    add(capability,dependencies,materials,state='ready')
            def join_data():
                data=[e for e in scoped if cap(e)==EXPERIMENT_RUN_CAPABILITY]
                checks=[e for e in scoped if cap(e)==CHECKER_REVIEW_CAPABILITY
                        and e['skill_result']['outputs']['accepted'] and nid(e) not in retired]
                # Qualification identity, not chronological proximity, joins the branches.
                for raw in data:
                    implementation=read(raw['skill_invocation']['inputs']['implementation_sha256'])
                    for checked in checks:
                        qualification=read(out(checked,'checker_review_sha256'))
                        if qualification['definition_review_sha256']==implementation['definition_review_sha256']:
                            add_once(VERIFY_CAPABILITY,[nid(raw),nid(checked)],dict(
                                experiment_result_sha256=out(raw,'experiment_result_sha256'),
                                checker_review_sha256=out(checked,'checker_review_sha256')))
            if capability_id==MEASUREMENT_PLAN:
                add_once(DEFINITION_CAPABILITY,[node_id],outputs)
            elif capability_id==DEFINITION_CAPABILITY:
                if outputs['accepted']:
                    add_once(CODE_GENERATE_CAPABILITY,[node_id],outputs)
                    add_once(MEASUREMENT_REVIEW,[node_id],outputs)
                else:
                    definition=read(outputs['definition_review_sha256'])
                    add_once(EXPERIMENT_DESIGN_CAPABILITY if definition['verdict']=='design_revision_required' else MEASUREMENT_PLAN,[node_id],outputs)
            elif capability_id==MEASUREMENT_REVIEW:
                if outputs['accepted']:
                    add_once(CHECKER_CAPABILITY,[node_id],outputs)
                else:
                    review=read(outputs['measurement_review_sha256'])
                    add_once(EXPERIMENT_DESIGN_CAPABILITY if review['verdict']=='design_revision_required' else MEASUREMENT_PLAN,[node_id],outputs)
            elif capability_id==CHECKER_CAPABILITY:
                if outputs['checks_passed']:
                    add_once(CHECKER_REVIEW_CAPABILITY,[node_id],outputs)
                else:
                    if checker_repair_allowed(history,execution,read):
                        add_once(CHECKER_CAPABILITY,[node_id],outputs)
                    add_once(MEASUREMENT_REVIEW,[node_id],outputs)
                    add_once(MEASUREMENT_PLAN,[node_id],outputs)
            elif capability_id==CODE_GENERATE_CAPABILITY:
                if outputs['ready_for_review']:
                    add_once(IMPLEMENTATION_REVIEW_CAPABILITY,[node_id],outputs)
            elif capability_id==IMPLEMENTATION_REVIEW_CAPABILITY:
                review=read(outputs['implementation_review_sha256'])
                if outputs['accepted']:
                    add_once(EXPERIMENT_RUN_CAPABILITY,[node_id],outputs)
                else:
                    add_once(EXPERIMENT_DESIGN_CAPABILITY if any(i['scientific_change'] for i in review['issues']) else CODE_GENERATE_CAPABILITY,[node_id],outputs)
            elif capability_id==CHECKER_REVIEW_CAPABILITY:
                if outputs['accepted']:
                    join_data()
                else:
                    add_once(CHECKER_CAPABILITY,[node_id],outputs)
                    add_once(MEASUREMENT_REVIEW,[node_id],outputs)
                    add_once(MEASUREMENT_PLAN,[node_id],outputs)
            elif capability_id==EXPERIMENT_RUN_CAPABILITY:
                join_data()
            elif capability_id==VERIFY_CAPABILITY:
                verification=read(outputs['verification_sha256'])
                if verification['comparison']['valid']:
                    add_once(RESULT_REVIEW_CAPABILITY,[node_id],outputs)
                else:
                    add_once(CHECKER_CAPABILITY,[node_id],outputs)
                    process=verification['operation']['result']
                    if process and process['exit_code']==0 and not verification.get('output_diagnostics'):
                        add_once(MEASUREMENT_REVIEW,[node_id],outputs)
                        add_once(MEASUREMENT_PLAN,[node_id],outputs)

        def reduce_measurement_choice():
            """Policy choices share the existing graph; formal review joins two explicit branches."""
            from .measurement_revision import checker_repair_allowed
            history=list(self.execution_by_node(context.store,context.plan).values())
            history=[e for e in history if e['skill_invocation']['plan_node_id']!=node_id]+[execution]
            done=[e for e in history if e['skill_result']['status']=='completed']
            def cap(e):return e['skill_invocation']['capability_id']
            def out(e,key):return str(e['skill_result']['outputs'][key])
            def nid(e):return str(e['skill_invocation']['plan_node_id'])
            def read(sha):return self.workspace.read_json(sha)
            def plan_of(e):
                if cap(e)==MEASUREMENT_PLAN:return out(e,'measurement_plan_sha256')
                return e['skill_invocation']['inputs'].get('measurement_plan_sha256')
            plan_sha=plan_of(execution)
            parents=set(nodes[node_id]['dependencies'])
            for sibling in nodes.values():
                if (capability_id!=CODE_GENERATE_CAPABILITY and sibling['node_id']!=node_id and sibling['state'] in {'ready','pending'}
                        and sibling['capability_id'] in {CHECKER_CAPABILITY,MEASUREMENT_REVIEW,MEASUREMENT_PLAN}
                        and set(sibling['dependencies'])==parents):
                    node_states.append((sibling['node_id'],'superseded'))
            def ensure_code(review_execution):
                if any(cap(e)==CODE_GENERATE_CAPABILITY and plan_of(e)==plan_sha for e in done):
                    return
                reviews={nid(e) for e in done if cap(e)==MEASUREMENT_REVIEW and plan_of(e)==plan_sha}
                if any(n['capability_id']==CODE_GENERATE_CAPABILITY and n['state'] in {'ready','pending'}
                       and reviews.intersection(n['dependencies']) for n in nodes.values()):
                    return
                add(CODE_GENERATE_CAPABILITY,[nid(review_execution)],{'measurement_plan_sha256':plan_sha},state='ready')
            def join():
                reviews=[e for e in done if cap(e)==MEASUREMENT_REVIEW and plan_of(e)==plan_sha]
                if not reviews or not reviews[-1]['skill_result']['outputs']['accepted']:
                    return
                review_sha=out(reviews[-1],'measurement_review_sha256')
                codes=[e for e in done if cap(e)==CODE_GENERATE_CAPABILITY and plan_of(e)==plan_sha
                       and e['skill_result']['outputs']['ready_for_review']]
                checkers=[e for e in done if cap(e)==CHECKER_CAPABILITY and plan_of(e)==plan_sha
                          and e['skill_result']['outputs']['checks_passed']
                          and e['skill_invocation']['inputs']['measurement_review_sha256']==review_sha]
                if not codes or not checkers:return
                code,checker=codes[-1],checkers[-1]
                dependencies=[nid(code),nid(checker)]
                if not any(n['capability_id']==IMPLEMENTATION_REVIEW_CAPABILITY
                           and n['state'] not in {'invalidated','superseded'}
                           and set(n['dependencies'])==set(dependencies) for n in nodes.values()):
                    add(IMPLEMENTATION_REVIEW_CAPABILITY,dependencies,
                        {'implementation_sha256':out(code,'implementation_sha256'),'checker_sha256':out(checker,'checker_sha256')},state='ready')
            if capability_id==MEASUREMENT_PLAN:
                # A changed definition retires pending work, retaining completed history as draft provenance.
                for sibling in nodes.values():
                    if sibling['node_id']!=node_id and sibling['state'] in {'ready','pending'} and sibling['capability_id'] in {
                            CODE_GENERATE_CAPABILITY,CHECKER_CAPABILITY,IMPLEMENTATION_REVIEW_CAPABILITY,MEASUREMENT_REVIEW}:
                        node_states.append((sibling['node_id'],'superseded'))
                add(MEASUREMENT_REVIEW,[node_id],outputs,state='ready')
            elif capability_id==MEASUREMENT_REVIEW:
                if outputs['accepted']:
                    ensure_code(execution)
                    add(CHECKER_CAPABILITY,[node_id],outputs,state='ready')
                else:
                    for sibling in nodes.values():
                        if sibling['state'] in {'ready','pending'} and sibling['capability_id'] in {
                                CODE_GENERATE_CAPABILITY,CHECKER_CAPABILITY,IMPLEMENTATION_REVIEW_CAPABILITY}:
                            node_states.append((sibling['node_id'],'superseded'))
                    review=read(outputs['measurement_review_sha256'])
                    if measurement_retry_allowed(history,execution,read):
                        add(EXPERIMENT_DESIGN_CAPABILITY if review['verdict']=='design_revision_required' else MEASUREMENT_PLAN,
                            [node_id],outputs,state='ready')
            elif capability_id==CHECKER_CAPABILITY:
                if outputs['checks_passed']:
                    if execution['skill_invocation']['inputs']['previous_verification_sha256']!=ZERO_SHA256:
                        add(IMPLEMENTATION_REVIEW_CAPABILITY,[node_id],outputs,state='ready')
                    else:
                        join()
                else:
                    if checker_repair_allowed(history,execution,read):
                        add(CHECKER_CAPABILITY,[node_id],outputs,state='ready')
                    add(MEASUREMENT_REVIEW,[node_id],outputs,state='ready')
                    add(MEASUREMENT_PLAN,[node_id],outputs,state='ready')
            elif capability_id==CODE_GENERATE_CAPABILITY:
                if outputs['ready_for_review']:
                    join()

        def proposal_gap(
            issues: Sequence[Mapping[str, object]],
        ) -> Mapping[str, object]:
            graph_sha = self.latest_execution_output(
                context.store,
                [(EVIDENCE_GRAPH_CAPABILITY, "evidence_graph_sha256")],
                plan=context.plan,
            )
            graph = validate_evidence_graph(self.workspace.read_json(graph_sha))
            if not graph["accepted_relation_sha256"]:
                raise ArtifactValidationError(
                    "Proposal evidence gap lacks a W11 relation."
                )
            view_sha = self.latest_execution_output(
                context.store,
                [(EVIDENCE_BIND_CAPABILITY, "evidence_view_sha256")],
                plan=context.plan,
            )
            view = validate_proposal_evidence_view(
                self.workspace.read_json(view_sha)
            )
            atom_id, required_relation = _proposal_gap_binding(view, issues)
            referenced = {
                str(item["artifact_sha256"])
                for item in view["evidence"]
                if str(item["evidence_id"])
                in {
                    str(evidence_id)
                    for issue in issues
                    for evidence_id in issue["evidence_ids"]
                }
            }
            if not referenced <= set(graph["accepted_relation_sha256"]):
                raise ArtifactValidationError(
                    "Proposal evidence gap view is not bound to the active W11 graph."
                )
            return build_evidence_gap(
                atom_id=atom_id,
                required_relation=required_relation,
                description="; ".join(
                    sorted(str(item["message"]) for item in issues)
                ),
                graph_sha256=graph_sha,
                exhausted_query_ids=[],
                status="open",
            )

        def install_recovery(gap_sha: str) -> None:
            focus = next(
                item
                for item in nodes.values()
                if item["capability_id"] == ATOM_FOCUS_CAPABILITY
                and item["state"] == "verified"
            )
            parsed_ids = {
                str(item["node_id"])
                for item in nodes.values()
                if item["capability_id"] == PDF_PARSE_CAPABILITY
                and item["state"] == "verified"
            }
            parsed_node_id = next(
                (
                    str(item["skill_invocation"]["plan_node_id"])
                    for item in reversed(execution_history(context.store))
                    if item["skill_invocation"]["capability_id"]
                    == PDF_PARSE_CAPABILITY
                    and item["skill_result"]["status"] == "completed"
                    and str(item["skill_invocation"]["plan_node_id"])
                    in parsed_ids
                ),
                None,
            )
            if parsed_node_id is None:
                raise ArtifactValidationError(
                    "Proposal full-text reinspection lacks a verified parsed corpus."
                )
            qualifier = {"gap_sha256": gap_sha, "source_node": node_id}
            add(
                QUERY_PLAN_CAPABILITY,
                [str(focus["node_id"])],
                {**qualifier, "strategy": "request_w11_evidence"},
                state="ready",
                prefix=REQUEST_EVIDENCE_PREFIX,
            )
            add(
                EVIDENCE_STATEMENT_CAPABILITY,
                [parsed_node_id, str(focus['node_id']), *sorted(n['node_id'] for n in nodes.values()
                    if n['capability_id'] == EVIDENCE_QUERY_CAPABILITY and n['state'] == 'verified')],
                {**qualifier, "strategy": "reinspect_existing_fulltext"},
                state="ready",
                prefix=REOPEN_SEARCH_PREFIX,
            )
            add(
                (
                    HYPOTHESIS_REVISE_CAPABILITY
                    if capability_id == HYPOTHESIS_REVIEW_CAPABILITY
                    else DESIGN_REVISE_CAPABILITY
                ),
                [node_id],
                {**qualifier, "strategy": "narrow_hypothesis"},
                state="ready",
                prefix=NARROW_PREFIX,
            )
            add(
                HYPOTHESIS_RIVAL_CAPABILITY,
                [node_id],
                {**qualifier, "strategy": "switch_hypothesis"},
                state="ready",
                prefix=SWITCH_PREFIX,
            )

        def install_hypothesis_alternatives(issue_sha: str) -> None:
            qualifier = {"issue_sha256": issue_sha, "source_node": node_id}
            add(
                HYPOTHESIS_REVISE_CAPABILITY,
                [node_id],
                {**qualifier, "strategy": "narrow_hypothesis"},
                state="ready",
                prefix=NARROW_PREFIX,
            )
            add(
                HYPOTHESIS_RIVAL_CAPABILITY,
                [node_id],
                {**qualifier, "strategy": "switch_hypothesis"},
                state="ready",
                prefix=SWITCH_PREFIX,
            )

        if capability_id in {EVIDENCE_BIND_CAPABILITY, EXPLORATION_BIND_CAPABILITY, RESEARCH_BIND_CAPABILITY}:
            add(PROBLEM_ANCHOR_CAPABILITY, [node_id], outputs)
        elif capability_id == PROBLEM_ANCHOR_CAPABILITY:
            add(HYPOTHESIS_COMPOSE_CAPABILITY, [node_id], outputs)
        elif capability_id in {
            HYPOTHESIS_COMPOSE_CAPABILITY,
            HYPOTHESIS_RIVAL_CAPABILITY,
            HYPOTHESIS_REVISE_CAPABILITY,
        }:
            add(HYPOTHESIS_SELECT_CAPABILITY, [node_id], outputs)
            from .run_control import control_config
            if (
                control_config(context.store.view)["target"]
                != "exploratory-experiment"
                and int(outputs["candidate_count"]) < 3
            ):
                add(HYPOTHESIS_RIVAL_CAPABILITY, [node_id], outputs)
        elif capability_id == HYPOTHESIS_SELECT_CAPABILITY:
            for sibling in nodes.values():
                if (
                    sibling["state"] == "ready"
                    and sibling['node_id'] != node_id
                    and sibling["capability_id"]
                    in {HYPOTHESIS_SELECT_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY}
                ):
                    node_states.append((str(sibling["node_id"]), "superseded"))
            add(HYPOTHESIS_REVIEW_CAPABILITY, [node_id], outputs)
            if self.joint_review:
                add(METHOD_DESIGN_CAPABILITY, [node_id], outputs)
        elif capability_id == HYPOTHESIS_REVIEW_CAPABILITY:
            review = validate_hypothesis_review(
                self.workspace.read_json(str(outputs["review_sha256"]))
            )
            if review["verdict"] == "accepted" and not self.joint_review:
                add(METHOD_DESIGN_CAPABILITY, [node_id], outputs)
            elif review['verdict'] != 'accepted':
                from .run_control import control_config

                target = control_config(context.store.view)["target"]
                gaps = [
                    item
                    for item in review["issues"]
                    if item["failure_class"] == "evidence_gap"
                ]
                if gaps and target != "exploratory-experiment":
                    gap = proposal_gap(gaps)
                    gap_sha = hashlib.sha256(canonical_json_bytes(gap)).hexdigest()
                    observations.append(gap)
                    install_recovery(gap_sha)
                other = [
                    item
                    for item in review["issues"]
                    if item["failure_class"] != "evidence_gap"
                ]
                if target == "exploratory-experiment" and review["issues"]:
                    install_hypothesis_alternatives(
                        str(outputs["review_sha256"])
                    )
                elif any(item["failure_class"] == "hard_blocker" for item in other):
                    add(
                        DESIGN_REVISE_CAPABILITY,
                        [node_id],
                        {"review_sha256": outputs["review_sha256"]},
                        state="ready",
                        prefix=HARD_BLOCK_PREFIX,
                    )
                elif other and not gaps:
                    install_hypothesis_alternatives(str(outputs["review_sha256"]))
        elif capability_id == METHOD_DESIGN_CAPABILITY:
            if self.joint_review:
                for sibling in nodes.values():
                    if sibling['capability_id'] == HYPOTHESIS_REVIEW_CAPABILITY and sibling['state'] in {'ready','pending'}:
                        node_states.append((sibling['node_id'], 'superseded'))
            add(EXPERIMENT_DESIGN_CAPABILITY, [node_id], outputs)
        elif capability_id == EXPERIMENT_DESIGN_CAPABILITY:
            add(DESIGN_REVIEW_CAPABILITY, [node_id], outputs)
        elif capability_id == DESIGN_REVIEW_CAPABILITY:
            ledger = validate_proposal_issue_ledger(
                self.workspace.read_json(str(outputs["ledger_sha256"]))
            )
            gaps = [
                item
                for item in ledger["issues"]
                if item["required_action"] == "request_evidence"
            ]
            from .run_control import control_config

            target = control_config(context.store.view)["target"]
            if gaps and target != "exploratory-experiment":
                gap = proposal_gap(gaps)
                gap_sha = hashlib.sha256(canonical_json_bytes(gap)).hexdigest()
                observations.append(gap)
                install_recovery(gap_sha)
            if ledger["issues"]:
                review_budget = validate_proposal_review_budget(
                    self.workspace.read_json(str(outputs["review_budget_sha256"]))
                )
                classes = {
                    str(item["failure_class"])
                    for item in ledger["issues"]
                    if item["required_action"] != "request_evidence"
                }
                if (
                    review_budget["revision_budget_exhausted"]
                    and classes - {"acquisition_required"}
                ):
                    add(
                        PROPOSAL_ADJUDICATE_CAPABILITY,
                        [node_id],
                        outputs,
                        state="ready",
                        prefix="node-proposal-adjudicate-",
                    )
                else:
                    strategies = []
                    if "overclaim" in classes:
                        strategies.append("narrow")
                    if "method_error" in classes:
                        strategies.append("method")
                    if "experiment_unidentifiable" in classes:
                        strategies.append("experiment")
                    if self.joint_review and not strategies and classes - {"acquisition_required"}:
                        # A design defect may still permit a changed local design.
                        strategies.append("experiment")
                    for strategy in strategies:
                        add(
                            DESIGN_REVISE_CAPABILITY,
                            [node_id],
                            {
                                "ledger_sha256": outputs["ledger_sha256"],
                                "strategy": strategy,
                            },
                            state="ready",
                            prefix=f"node-proposal-revise-{strategy}-",
                        )
                    if "acquisition_required" in classes:
                        add(
                            EXECUTION_CARD_CAPABILITY,
                            [node_id],
                            outputs,
                            state="ready",
                            prefix="node-proposal-resource-card-",
                        )
                    if "hard_blocker" in classes:
                        add(
                            DESIGN_REVISE_CAPABILITY,
                            [node_id],
                            {"ledger_sha256": outputs["ledger_sha256"]},
                            state="ready",
                            prefix=HARD_BLOCK_PREFIX,
                        )
                    if not strategies and not classes.intersection(
                        {"acquisition_required", "hard_blocker"}
                    ) and not gaps:
                        raise ArtifactValidationError(
                            "Proposal review has no honest continuation."
                        )
            else:
                add(EXECUTION_CARD_CAPABILITY, [node_id], outputs)
        elif capability_id == PROPOSAL_ADJUDICATE_CAPABILITY:
            adjudication = validate_proposal_adjudication(
                self.workspace.read_json(str(outputs["adjudication_sha256"]))
            )
            decision = str(adjudication["decision"])
            if decision in {"accept_limited", "resource_pending"}:
                add(
                    EXECUTION_CARD_CAPABILITY,
                    [node_id],
                    outputs,
                    state="ready",
                    prefix="node-proposal-adjudicated-card-",
                )
            elif decision == "stop_to_paper":
                if not self.paper_phase:
                    raise ArtifactValidationError(
                        "Adjudicated paper route requires the frozen paper phase."
                    )
                add(
                    PAPER_COMPOSE_CAPABILITY,
                    [node_id],
                    outputs,
                    state="ready",
                    prefix="node-proposal-stop-to-paper-",
                )
        elif capability_id == EXECUTION_CARD_CAPABILITY:
            from .proposal_contracts import validate_complete_execution_card
            card = validate_complete_execution_card(
                self.workspace.read_json(str(outputs['execution_card_sha256']))
            )
            if card.get('execution_target') == 'subject_api':
                add(SUBJECT_API_CAPABILITY, [node_id], outputs, state='ready')
            else:
                adopted=self.grouped and context.store.view.reference('experiment_inputs','current') is not None
                add(RESOURCE_PREPARE_CAPABILITY if adopted else PACKAGE_PROJECT_CAPABILITY, [node_id], outputs,
                    state='ready' if adopted else 'pending')
        elif capability_id == PACKAGE_PROJECT_CAPABILITY:
            from .run_control import control_config
            if control_config(context.store.view)['target'] == 'exploratory-experiment':
                add(RESOURCE_PREPARE_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == ADOPT_CAPABILITY:
            add(RESOURCE_PREPARE_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == RESOURCE_PREPARE_CAPABILITY:
            if outputs["ready_for_coding"] is True:
                add(MEASUREMENT_PLAN if self.grouped else CODE_GENERATE_CAPABILITY, [node_id], outputs, state="ready")
            elif self.joint_review:
                # A resource problem is an input to a Policy-selected redesign,
                # not a scientific rejection or a forced resource replacement.
                add(EXPERIMENT_DESIGN_CAPABILITY, [node_id], outputs, state="ready")
                if self.continuous:
                    # Policy can wait for user-provided resources and select
                    # the same card's recheck after resume, without redesign.
                    add(RESOURCE_PREPARE_CAPABILITY, [node_id], outputs, state="ready")
        elif self.separated and capability_id in {MEASUREMENT_PLAN,DEFINITION_CAPABILITY,MEASUREMENT_REVIEW,
                CHECKER_CAPABILITY,CHECKER_REVIEW_CAPABILITY,CODE_GENERATE_CAPABILITY,IMPLEMENTATION_REVIEW_CAPABILITY,
                EXPERIMENT_RUN_CAPABILITY,VERIFY_CAPABILITY}:
            reduce_collection_choice()
        elif self.repairable and capability_id in {MEASUREMENT_PLAN,MEASUREMENT_REVIEW,CHECKER_CAPABILITY,CODE_GENERATE_CAPABILITY}:
            reduce_measurement_choice()
        elif capability_id == MEASUREMENT_PLAN:
            add(MEASUREMENT_REVIEW, [node_id], outputs, state="ready")
        elif capability_id == MEASUREMENT_REVIEW:
            if outputs['accepted']:
                add(CHECKER_CAPABILITY, [node_id], outputs, state='ready')
            elif measurement_retry_allowed(execution_history(context.store),execution,self.workspace.read_json):
                review=self.workspace.read_json(str(outputs['measurement_review_sha256']))
                add(EXPERIMENT_DESIGN_CAPABILITY if review['verdict']=='design_revision_required' else MEASUREMENT_PLAN,
                    [node_id], outputs, state='ready')
        elif capability_id == CHECKER_CAPABILITY:
            if outputs['checks_passed']:
                recheck=execution['skill_invocation']['inputs']['previous_verification_sha256']!=ZERO_SHA256
                add(IMPLEMENTATION_REVIEW_CAPABILITY if recheck else CODE_GENERATE_CAPABILITY, [node_id], outputs, state='ready')
            elif measurement_retry_allowed(execution_history(context.store),execution,self.workspace.read_json):
                add(CHECKER_CAPABILITY, [node_id], outputs, state='ready')
        elif capability_id == CODE_GENERATE_CAPABILITY:
            if outputs["ready_for_review"] is True:
                add(IMPLEMENTATION_REVIEW_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == IMPLEMENTATION_REVIEW_CAPABILITY:
            review = validate_implementation_review(
                self.workspace.read_json(str(outputs["implementation_review_sha256"]))
            )
            if review["verdict"] == "accepted":
                recheck=self.grouped and review.get('original_result_sha256',ZERO_SHA256)!=ZERO_SHA256
                add(VERIFY_CAPABILITY if recheck else EXPERIMENT_RUN_CAPABILITY, [node_id], outputs, state="ready")
            elif not any(item["scientific_change"] for item in review["issues"]):
                add(CODE_GENERATE_CAPABILITY, [node_id], outputs, state="ready")
            else:
                add(EXPERIMENT_DESIGN_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == EXPERIMENT_RUN_CAPABILITY:
            add(VERIFY_CAPABILITY if self.grouped else RESULT_REVIEW_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == SUBJECT_API_CAPABILITY:
            add(RESULT_REVIEW_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == VERIFY_CAPABILITY:
            verification=self.workspace.read_json(str(outputs['verification_sha256']))
            if 'verification_process_failed' in verification['comparison']['errors']:
                add(CHECKER_CAPABILITY,[node_id],outputs,state='ready')
            else:
                add(RESULT_REVIEW_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == RESULT_REVIEW_CAPABILITY:
            for feedback_capability in FEEDBACK_ACTIONS:
                add(feedback_capability, [node_id], outputs, state="ready")
        elif capability_id in FEEDBACK_ACTIONS:
            for sibling in nodes.values():
                if (sibling["node_id"] != node_id and sibling["state"] == "ready"
                        and sibling["capability_id"] in FEEDBACK_ACTIONS):
                    node_states.append((str(sibling["node_id"]), "superseded"))
            decision = validate_feedback_decision(
                self.workspace.read_json(str(outputs["feedback_decision_sha256"]))
            )
            action = str(decision["action"])
            if action == "repair":
                add(CODE_GENERATE_CAPABILITY, [node_id], outputs, state="ready")
            elif action in {"revise_proposal", "expand_experiment"}:
                add(EXPERIMENT_DESIGN_CAPABILITY, [node_id], outputs, state="ready")
            elif action == "supplement_evidence":
                request_id = add(EVIDENCE_REQUEST_CAPABILITY, [node_id], outputs, state="ready")
                # Recording a request is only the first step.  Put the actual
                # query-plan choice back in the normal evidence capability
                # menu, so Policy can choose search/read/relation work instead
                # of leaving an open request as a dead end.
                add(QUERY_PLAN_CAPABILITY, [request_id],
                    {"source_feedback_node": node_id, "evidence_request": request_id},
                    state="ready", prefix=REQUEST_EVIDENCE_PREFIX)
            elif action == "stop" and self.paper_phase:
                add(PAPER_COMPOSE_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == PAPER_COMPOSE_CAPABILITY:
            add(PAPER_REVIEW_CAPABILITY, [node_id], outputs, state="ready")
        elif capability_id == PAPER_REVIEW_CAPABILITY:
            review = self.workspace.read_json(str(outputs["paper_review_sha256"]))
            if outputs["accepted"] is True:
                add(PAPER_EXPORT_CAPABILITY, [node_id], outputs, state="ready")
            elif review["verdict"] == "revision_required":
                revisions = [item for item in nodes.values()
                    if item["capability_id"] == PAPER_COMPOSE_CAPABILITY
                    and any(nodes[parent]["capability_id"] == PAPER_REVIEW_CAPABILITY
                            for parent in item["dependencies"]
                            if parent in nodes)]
                if not revisions:
                    add(PAPER_COMPOSE_CAPABILITY, [node_id],
                        {"previous_manuscript_sha256": review["manuscript_sha256"],
                         "paper_review_sha256": str(outputs["paper_review_sha256"])},
                        state="ready")
        return CapabilityReduction(
            node_states=tuple(node_states),
            continuations=tuple(continuations),
            observations=tuple(observations),
        )


__all__ = [
    "ACQUIRE_PREFIX",
    "HARD_BLOCK_PREFIX",
    "NARROW_PREFIX",
    "PROPOSAL_PRIMARY_OUTPUT",
    "RECOVERY_RELATION_PREFIX",
    "RECOVERY_SEARCH_PREFIX",
    "REOPEN_SEARCH_PREFIX",
    "REQUEST_EVIDENCE_PREFIX",
    "REVISION_CONTINUATION_PREFIX",
    "SWITCH_PREFIX",
    "ProposalDesignCoordinator",
    "active_nodes",
    "proposal_policy_obligations",
]
