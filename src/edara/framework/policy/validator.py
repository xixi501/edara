"""Deterministic validation of a model-produced PolicyDecision."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from .models import PolicyDecision, RESEARCH_ACTIONS
from .science_models import EXPERIMENT_ACTIONS, EXPERIMENT_KINDS


HIGH_RISK = {"scout", "intake", "admit", "p2", "supplement"}


def requires_audit(decision: PolicyDecision) -> bool:
    if decision.action in {"review_portfolio", "compare_candidates"}:
        return False
    if decision.action == "conclude" and decision.parameters.get("status") == "preparation_ready":
        return False
    from ..research.policy import PLAN_POLICY
    if decision.review_policy_version == PLAN_POLICY and decision.artifact_kind == "experiment_plan" and decision.action in {"author_artifact", "review_version"}:
        return False
    if decision.review_policy_version == PLAN_POLICY and decision.action == "conclude" and decision.parameters.get("status") in {"plan_reviewed", "plan_delivered", "preparation_ready"}:
        return False
    if decision.action in {"prepare_resources", "implement_experiment", "verify_implementation"} and decision.parameters.get("preparation_protocol") == "experiment-preparation/v1":
        return False
    from ..research.policy import is_light
    if (is_light(decision.review_policy_version) and decision.action not in EXPERIMENT_ACTIONS
            and decision.artifact_kind not in EXPERIMENT_KINDS):
        from .light import early_research_end
        return early_research_end(decision.model_dump(mode="json"))
    if decision.action in {"request_user_input", "seek_evidence"}:
        return False
    if decision.action in RESEARCH_ACTIONS and decision.action != "inspect":
        return True
    if decision.action != "dispatch":
        return False
    if decision.role in HIGH_RISK:
        return True
    return decision.role == "p3"


def validate(decision: PolicyDecision, observation: dict, *, allow_new_version: bool,
             remaining_microusd: int) -> list[str]:
    if observation.get("schema_version") == "policy-research/v1":
        return validate_research(decision, observation, remaining_microusd=remaining_microusd)
    errors = []
    state = observation["state"]
    allowed = {item["role"] for item in observation.get("allowed", [])}
    if decision.action == "stop":
        if decision.role is not None or decision.target is not None:
            errors.append("stop must not set role/target")
        return errors
    if decision.action == "inspect":
        if not decision.target:
            errors.append("inspect requires target")
        return errors
    if decision.action != "dispatch":
        errors.append("unknown action")
        return errors
    if decision.role is None:
        errors.append("dispatch requires role")
        return errors
    if decision.role not in allowed:
        errors.append(f"role {decision.role} is not allowed by current observation")
    if decision.new_version and not allow_new_version:
        errors.append("new_version requires --allow-new-version")
    if decision.new_version and decision.role != "p3":
        errors.append("only p3 may create a new version")
    if decision.budget_microusd > remaining_microusd:
        errors.append("action budget exceeds remaining policy budget")
    if decision.role in {"p3", "p4b", "admit", "intake"} and decision.budget_microusd <= 0:
        errors.append("dispatch requires a positive budget")
    if decision.role in {"admit", "intake"} and decision.budget_microusd < 20_000:
        errors.append("admit/intake requires at least 20000 microUSD")
    if decision.role == "p2":
        brief = observation.get("topic_brief") or {}
        coverage = observation.get("coverage") or {}
        if state.get("papers", 0) == 0:
            errors.append("p2 requires a nonempty corpus")
        if brief:
            if state.get("papers", 0) < int(brief.get("min_papers") or 3):
                errors.append("p2 requires min_papers")
            if not coverage.get("sufficient") and not decision.accept_coverage_gap:
                errors.append("p2 with insufficient coverage requires accept_coverage_gap")
    if decision.role == "p3" and not state.get("p2_brief"):
        errors.append("p3 requires a complete P2")
    if decision.role == "p4b" and not state.get("p3_review"):
        errors.append("p4b requires a reviewed P3")
    if decision.role == "supplement" and not state.get("pending_supplements"):
        errors.append("supplement requires a pending request")
    if decision.role in {"p4b", "supplement"} and observation.get("constraints", {}).get("skip_optional"):
        errors.append("optional roles are disabled by skip_optional")
    if decision.role == "admit":
        candidates = {item.get("hit_id") for item in observation.get("candidates", [])}
        if not decision.target or decision.target not in candidates:
            errors.append("admit target must be a current scout candidate")
    if decision.role == "p2" and state.get("p2_brief"):
        errors.append("p2 is already complete")
    return errors


def validate_research(decision, observation, *, remaining_microusd):
    errors = []
    if decision.review_policy_version and decision.review_policy_version != observation.get("review_policy_version"):
        errors.append("review policy changed after this decision was frozen")
    from .action_contract import decision_diagnostics, decision_operation
    errors.extend(item["code"] + " at " + item["field_path"] for item in decision_diagnostics(decision, observation))
    from .offers import PROTOCOL, binding_errors
    if decision.command_protocol == PROTOCOL:
        operation = decision_operation(decision.model_dump(mode="json"))
        errors.extend(binding_errors(decision.action, decision.artifact_kind, operation,
                                     decision.target_version, decision.parent_versions, observation))
        if decision.action in {"author_artifact", "assess_evidence"}:
            valid_evidence = {identity for identity, binding in observation.get("evidence_bindings", {}).items()
                              if binding and not str(binding).startswith("unavailable:")}
            if not decision.evidence_refs or not set(decision.evidence_refs) <= valid_evidence:
                errors.append("scientific authoring and assessment require exact admitted body evidence")
    if decision.action not in {item["action"] for item in observation.get("legal_actions", [])}:
        errors.append("action is not legal in this research observation; coarse dispatch/stop are historical only")
    mandate = observation.get("mandate") or {}
    if decision.artifact_kind and decision.artifact_kind not in mandate.get("allowed_artifact_kinds", []):
        errors.append("artifact kind exceeds the explicit research mandate")
    if decision.mandate_version != mandate.get("version_id"):
        errors.append("mandate_version must match the frozen research authorization")
    if decision.observation_id != observation.get("observation_id"):
        errors.append("observation_id must match the scientific snapshot")
    research = observation.get("research", {})
    contract = research.get("topic_contract") or {}
    if decision.contract_version != contract.get("version_id"):
        errors.append("contract_version must match the current contract")
    tree = observation.get('research_tree')
    if tree and decision.expected_active_path_revision != tree['active_path_revision']:
        errors.append('expected_active_path_revision must match the exact active research path')
    if not tree and decision.expected_selection_revision != research.get("selection_revision", 0):
        errors.append("expected_selection_revision must be explicit and current")
    if decision.role or decision.new_version or decision.accept_coverage_gap:
        errors.append("research actions do not use legacy roles or coverage overrides")
    # A cap limits an action; it is not an upfront reservation. Policy/audit costs
    # may have reduced availability since observation. R2 checks the exact quote.
    if decision.command_protocol != PROTOCOL and decision.budget_microusd > remaining_microusd:
        errors.append("action budget exceeds available execution authorization")
    versions = {item["version_id"]: item for item in research.get("artifacts", [])}
    if decision.target_version:
        target = versions.get(decision.target_version)
        if target is None or decision.expected_head != target["version_id"]:
            errors.append("target_version and expected_head must name an exact current artifact")
    for parent in decision.parent_versions:
        if parent not in versions:
            errors.append("parent_versions must refer to current exact versions")
    if decision.action == "inspect" and not (decision.target or decision.target_version):
        errors.append("inspect requires an exact stored identity")
    if decision.action in {"author_artifact", "seek_evidence", "assess_evidence", "synthesize_study", "execute_experiment"}:
        if not decision.proposed_change or not decision.expected_information_or_resolution:
            errors.append("research investment needs a concrete change and expected information or resolution")
        from .reopening import PROTOCOLS as REOPEN_PROTOCOLS
        reopening = (decision.action=='author_artifact'
                     and decision.parameters.get('reopen_contract') in REOPEN_PROTOCOLS
                     and bool(decision.parameters.get('reopen_basis')))
        atom_bound = False
        batch_targets = decision.parameters.get('members', []) if decision.action == 'seek_evidence' else []
        single_target = decision.parameters.get('evidence_target')
        targets = ([item.get('evidence_target') for item in batch_targets]
                   if batch_targets else
                   [single_target] if decision.action == 'seek_evidence' and isinstance(single_target, dict) else [])
        if targets:
            from .atom_evidence import make_target
            bindings = list(observation.get('atom_evidence_targets', []))
            bindings.extend({k: n['target'][k] for k in ('atom_id', 'atom_sha256', 'proposition', 'mechanism', 'conditions', 'measurement')}
                            for n in observation.get('atom_evidence_needs', []))
            checked = []
            for target in targets:
                binding = next((b for b in bindings if b['atom_id'] == target.get('atom_id')), None)
                try:
                    checked.append(bool(binding and target == make_target(binding, target.get('requested_need'),
                        target.get('search_scope'), observation.get('atom_evidence_limits'))))
                except FrameworkError:
                    checked.append(False)
            atom_bound = bool(checked) and all(checked)
            if not atom_bound:
                errors.append('atom evidence must bind the supplied exact atom and frozen limits')
        if not decision.problem_ids and not reopening and not atom_bound and decision.action not in {"review_portfolio", "compare_candidates"}:
            errors.append("research investment must identify its questions or problems")
        if not decision.strategy.get("kind") or not decision.strategy.get("mechanism"):
            errors.append("strategy needs a kind and a substantive mechanism")
    if decision.action in {"author_artifact", "synthesize_study"}:
        if not decision.artifact_kind:
            errors.append("author_artifact requires a typed artifact kind")
        if decision.artifact_kind in {"method", "proposal", *EXPERIMENT_KINDS} and not decision.parent_versions:
            errors.append("downstream authors need precise stage parents")
        if decision.artifact_kind in {"method", "proposal", "experiment_plan", "result_assessment"}:
            kind = {"method": "idea", "proposal": "method", "experiment_plan": "proposal", "result_assessment": "experiment_plan"}[decision.artifact_kind]
            parents = [versions[p] for p in decision.parent_versions if p in versions and versions[p]["kind"] == kind]
            from .plan_completion import closing_binding
            if len(parents) != 1 or (parents[0]["eligibility"]["qualification"] != "eligible" and not closing_binding(observation, decision.action, decision.artifact_kind, "create", decision.target_version, decision.parent_versions)):
                errors.append("the exact stage parent must be R1 eligible before authoring is purchased")
            if decision.artifact_kind == "method" and parents and not tree:
                selected = research.get("current_selection")
                if not selected or selected["version_id"] != parents[0]["version_id"]:
                    errors.append("Method must use the currently selected exact Idea")
        if decision.artifact_kind == "study_synthesis":
            assessments = [versions[p] for p in decision.parent_versions if p in versions and versions[p]["kind"] == "result_assessment"]
            if not assessments or any(p["eligibility"]["qualification"] != "eligible" for p in assessments):
                errors.append("Study synthesis requires independently qualified exact ResultAssessments")
    withdrawing = decision.action == "select_candidate" and decision.parameters.get("operation") == "withdraw"
    if (decision.action in {"review_version", "review_result", "select_candidate", "handoff_writing"} and not withdrawing) and not decision.target_version:
        errors.append("review and selection require an exact version")
    if decision.action in {"review_version", "review_result"} and decision.target_version in versions:
        if versions[decision.target_version]["kind"] not in mandate.get("allowed_artifact_kinds", []):
            errors.append("review target kind exceeds the explicit research mandate")
    if decision.action in EXPERIMENT_ACTIONS:
        if decision.action == "review_result" and versions.get(decision.target_version, {}).get("kind") != "result_assessment":
            errors.append("review_result targets one exact ResultAssessment")
        elif decision.action == "synthesize_study" and decision.artifact_kind != "study_synthesis":
            errors.append("synthesize_study authors one StudySynthesis")
        elif decision.action == "handoff_writing":
            target = versions.get(decision.target_version, {})
            if target.get("kind") != "study_synthesis" or target.get("eligibility", {}).get("qualification") != "eligible":
                errors.append("Writing handoff requires R1-qualified StudySynthesis")
        elif decision.action == "prepare_resources":
            target = versions.get(decision.target_version, {})
            if target.get("kind") not in {"proposal", "experiment_plan"} or target.get("eligibility", {}).get("qualification") != "eligible":
                errors.append("Resource preparation requires an exact qualified Proposal or Plan")
        elif decision.action not in {"review_result", "synthesize_study"}:
            plans = [versions[p] for p in {decision.target_version, *decision.parent_versions} if p in versions and versions[p]["kind"] == "experiment_plan"]
            if len(plans) != 1 or plans[0]["eligibility"]["qualification"] != "eligible":
                errors.append("Experimental work requires one exact R1-qualified Plan")
            if "experiment_plan" not in mandate.get("allowed_artifact_kinds", []):
                errors.append("Experimental work requires explicit Plan authority")
    if withdrawing and not research.get("current_selection"):
        errors.append("selection withdrawal requires an existing selection")
    if withdrawing and decision.budget_microusd != 0:
        errors.append("selection maintenance is a zero-cost action and cannot authorize provider sends")
    if decision.action == "select_candidate" and not withdrawing and decision.target_version in versions:
        target = versions[decision.target_version]
        if target["kind"] != "idea" or target["eligibility"]["qualification"] != "eligible":
            errors.append("only an R1-eligible Idea can be selected")
    if decision.action == "conclude":
        status = decision.parameters.get("status")
        if status not in {"design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "direction_abandoned", "inconclusive", "needs_user_decision",
                          "needs_resources", "technical_blocked"}:
            errors.append("conclusion must state a supported design or bounded stopping status")
        from .science_models import conclusion_field_errors
        errors.extend(conclusion_field_errors(status, decision.parameters.get("scope"), decision.parameters.get("alternatives")))
        if "search_disposition_inputs" in decision.parameters:
            from .search_dispositions import report_errors
            coverage_errors = report_errors(decision.parameters.get("search_dispositions", []),
                observation.get("run_requirements", {}).get("disposition_inputs", []))
            errors.extend(item["code"] for item in coverage_errors)
    # A missing technical outcome cannot be turned into another scientific attempt.
    if decision.action in {"author_artifact", "synthesize_study", "execute_experiment"}:
        affected = set(decision.parent_versions) | {decision.target_version}
        from .plan_completion import closing_binding, deferred_review_pending
        closing_task = closing_binding(observation, decision.action, decision.artifact_kind,
            decision_operation(decision.model_dump(mode="json")), decision.target_version, decision.parent_versions)
        for pending in observation.get("technical_pending", []):
            if closing_task and deferred_review_pending(observation, pending):
                continue
            if pending.get("version_id") in affected:
                errors.append("resolve the original technical operation before revising its dependent science")
    return errors


def require_valid(decision: PolicyDecision, observation: dict, *, allow_new_version: bool,
                  remaining_microusd: int) -> None:
    errors = validate(decision, observation, allow_new_version=allow_new_version,
                      remaining_microusd=remaining_microusd)
    if errors:
        error = FrameworkError("invalid_policy_decision", "; ".join(errors))
        if observation.get("schema_version") == "policy-research/v1":
            from .action_contract import decision_diagnostics, decision_operation
            diagnostics = decision_diagnostics(decision, observation)
            if diagnostics:
                error.diagnostics = {"classification": "task_contract", "failures": diagnostics, "next_action": "observe_again"}
        raise error
