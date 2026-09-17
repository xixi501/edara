from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol, Sequence
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .experiment_resources import RESOURCE_PREPARE_CAPABILITY, prepare_experiment_resources
from .proposal_contracts import PROPOSAL_HYPOTHESIS_REVIEW_RULES, ZERO_SHA256, COMPLETE_EXPERIMENT_PLAN_SCHEMA, build_agent_proposal_package, build_complete_experiment_plan, build_hypothesis_semantic_fingerprint, build_hypothesis_candidate, build_hypothesis_review, build_hypothesis_set, build_method_design, build_minimum_experiment_plan, build_problem_anchor, build_proposal_adjudication, build_proposal_design_review_binding, build_proposal_issue, build_proposal_issue_from_finding, build_proposal_issue_ledger, build_proposal_review_budget, build_proposal_revision, compile_complete_execution_card, compile_diagnostic_execution_card, validate_execution_card, validate_experiment_plan, validate_hypothesis_candidate, validate_hypothesis_review, validate_hypothesis_set, validate_method_design, validate_problem_anchor, validate_proposal_evidence_binding, validate_proposal_evidence_membership, validate_proposal_evidence_view, validate_proposal_issue_ledger, validate_proposal_review_budget, validate_proposal_role_identities
from .research_contracts import validate_research_model_call, validate_research_scope
from .research_evidence_skills import ResearchWorkspace
from .skill import SkillPort, SkillRegistry
from .skill_contracts import build_skill_result, build_skill_spec, validate_skill_invocation

PROBLEM_ANCHOR_CAPABILITY = "proposal.problem.anchor"


HYPOTHESIS_COMPOSE_CAPABILITY = "proposal.hypothesis.compose"


HYPOTHESIS_RIVAL_CAPABILITY = "proposal.hypothesis.rival.expand"


HYPOTHESIS_REVISE_CAPABILITY = "proposal.hypothesis.revise"


HYPOTHESIS_REVIEW_CAPABILITY = "proposal.hypothesis.review"


HYPOTHESIS_SELECT_CAPABILITY = "proposal.hypothesis.select"


METHOD_DESIGN_CAPABILITY = "proposal.method.design"


EXPERIMENT_DESIGN_CAPABILITY = "proposal.experiment.minimum.design"


DESIGN_REVIEW_CAPABILITY = "proposal.design.review"


DESIGN_REVISE_CAPABILITY = "proposal.design.revise"


PROPOSAL_ADJUDICATE_CAPABILITY = "proposal.adjudicate"


EXECUTION_CARD_CAPABILITY = "proposal.execution_card.compile"


PACKAGE_PROJECT_CAPABILITY = "proposal.package.project"


_HYPOTHESIS_MODEL_FIELDS = frozenset(
    {
        "assumptions",
        "falsification_rule",
        "intervention",
        "mechanism",
        "observable_prediction",
        "rival_explanation",
        "scope",
        "unknowns",
    }
)


_METHOD_MODEL_FIELDS = frozenset(
    {
        "baseline_difference",
        "excluded_complexity",
        "formalism",
        "inputs",
        "intervention_location",
        "mechanism",
        "outputs",
    }
)


_EXPERIMENT_MODEL_REQUIRED_FIELDS = frozenset(
    {
        "ablations",
        "assets",
        "baselines",
        "claim",
        "comparators",
        "control_variables",
        "dependent_variables",
        "development_split",
        "expected_artifacts",
        "experiment_kind",
        "failure_interpretation",
        "inconclusive_interpretation",
        "independent_variables",
        "measurements",
        "metrics",
        "non_goals",
        "procedures",
        "repetitions",
        "research_question",
        "resource_requirements",
        "seeds",
        "stop_conditions",
        "success_rule",
    }
)

_EXPERIMENT_MODEL_OPTIONAL_FIELDS = frozenset({'execution_target', 'subject_api'})

_EXPERIMENT_MODEL_FIELDS = _EXPERIMENT_MODEL_REQUIRED_FIELDS | _EXPERIMENT_MODEL_OPTIONAL_FIELDS


class ProposalProposerPort(Protocol):
    identity: Mapping[str, object]

    def compose_hypothesis(
        self,
        *,
        anchor: Mapping[str, object],
        evidence_view: Mapping[str, object],
        parent: Mapping[str, object] | None,
        trigger_reason: str,
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def revise_hypothesis(
        self,
        *,
        candidate: Mapping[str, object],
        evidence_view: Mapping[str, object],
        review: Mapping[str, object],
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def design_method(
        self,
        *,
        candidate: Mapping[str, object],
        evidence_view: Mapping[str, object],
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def design_experiment(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        feedback: Mapping[str, object] | None = None,
        subject_api_catalog: Sequence[Mapping[str, object]] = (),
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def revise(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        experiment: Mapping[str, object],
        issues: Sequence[Mapping[str, object]],
        strategy: str,
    ) -> tuple[Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]]: ...


class ProposalReviewerPort(Protocol):
    identity: Mapping[str, object]

    def review_hypothesis(
        self,
        *,
        candidate: Mapping[str, object],
        evidence_view: Mapping[str, object],
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def review_design(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        experiment: Mapping[str, object],
        evidence_view: Mapping[str, object],
    ) -> tuple[Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]]: ...

    def adjudicate(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        experiment: Mapping[str, object],
        evidence_view: Mapping[str, object],
        ledger: Mapping[str, object],
        review_budget: Mapping[str, object],
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _proposal_issue_fingerprint(issue: Mapping[str, object]) -> str:
    return _digest(
        {
            "failure_class": issue["failure_class"],
            "rule_id": issue["rule_id"],
            "target_paths": issue["target_paths"],
        }
    )


_IDENTITY_FIELDS = {"adapter_id", "model_id", "provider_endpoint_id"}


def _model_identity(value: object, context: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != _IDENTITY_FIELDS:
        raise ArtifactValidationError(f"{context} is invalid.")
    identity: dict[str, str] = {}
    for field in sorted(_IDENTITY_FIELDS):
        item = value[field]
        if not isinstance(item, str) or not item or item != item.strip():
            raise ArtifactValidationError(f"{context} is invalid.")
        identity[field] = item
    return identity


def _exact_model_payload(
    value: object, *, fields: frozenset[str], context: str,
    optional: frozenset[str] = frozenset(),
) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ArtifactValidationError(f"{context} fields are invalid.")
    actual = set(value)
    if not fields <= actual or not actual <= fields | optional:
        missing = sorted(fields - actual)
        extra = sorted(actual - fields - optional)
        raise ArtifactValidationError(
            f"{context} fields are invalid; missing={missing}, extra={extra}."
        )
    return {field: value[field] for field in sorted(actual)}


def _exact_revision_operations(value: object) -> list[dict[str, object]]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ArtifactValidationError("Proposal revision operations are invalid.")
    operations = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {"path", "value"}:
            raise ArtifactValidationError(
                "Proposal revision operation fields are invalid."
            )
        operations.append({"path": item["path"], "value": item["value"]})
    return operations


def _independent_identities(
    proposer_identity: object, reviewer_identity: object
) -> tuple[dict[str, str], dict[str, str]]:
    identities = validate_proposal_role_identities(
        proposer_identity=proposer_identity,
        reviewer_identity=reviewer_identity,
    )
    return identities["proposer"], identities["reviewer"]


def _validate_bound_reviewer_receipt(
    workspace: ResearchWorkspace,
    receipt_sha256: object,
    reviewer_identity: object,
) -> dict[str, object]:
    identity = _model_identity(reviewer_identity, "Proposal reviewer identity")
    digest = str(receipt_sha256)
    try:
        stored = workspace.read_json(digest)
    except (FileNotFoundError, KeyError, OSError) as error:
        raise ArtifactValidationError(
            "Proposal reviewer receipt artifact is unavailable."
        ) from error
    receipt = validate_research_model_call(stored)
    if (
        _digest(receipt) != digest
        or receipt["role"] != "research_reviewer"
        or receipt["endpoint_id"] != identity["provider_endpoint_id"]
        or receipt["configured_model"] != identity["model_id"]
        or receipt["response_model"] != identity["model_id"]
    ):
        raise ArtifactValidationError(
            "Proposal reviewer receipt differs from its bound identity."
        )
    return receipt


def _reviewer_finding(
    value: object,
    *,
    candidate_sha256: str,
    allowed_rules: set[str] | None = None,
) -> dict[str, object]:
    return build_proposal_issue_from_finding(
        value,
        candidate_sha256=candidate_sha256,
        allowed_rules=None if allowed_rules is None else sorted(allowed_rules),
    )


def _validate_issue_evidence(
    issues: Sequence[Mapping[str, object]], evidence_view: Mapping[str, object]
) -> None:
    for issue in issues:
        validate_proposal_evidence_membership(
            issue["evidence_ids"],
            evidence_view,
            context="Proposal reviewer Evidence",
            allow_empty=True,
        )


def _validate_candidate_evidence(
    candidate: Mapping[str, object], evidence_view: Mapping[str, object]
) -> None:
    validate_proposal_evidence_binding(
        candidate,
        evidence_view,
        context="Proposal candidate",
        allow_empty=evidence_view.get("schema_version") in {
            "edara.proposal-evidence-view/v3",
            "edara.proposal-evidence-view/v4",
        },
    )


def _validate_design_chain(
    *,
    candidate: Mapping[str, object],
    method: Mapping[str, object],
    experiment: Mapping[str, object],
    evidence_view: Mapping[str, object],
) -> None:
    _validate_candidate_evidence(candidate, evidence_view)
    candidate_sha = _digest(candidate)
    method_sha = _digest(method)
    if method["candidate_sha256"] != candidate_sha:
        raise ArtifactValidationError("Proposal method is bound to another hypothesis.")
    if method["evidence_view_sha256"] != _digest(evidence_view):
        raise ArtifactValidationError("Proposal method evidence view drifted.")
    if not set(method["evidence_ids"]) <= set(candidate["evidence_ids"]):
        raise ArtifactValidationError("Proposal method cites unbound Evidence.")
    if experiment["candidate_sha256"] != candidate_sha:
        raise ArtifactValidationError("Proposal experiment is bound to another hypothesis.")
    if experiment["method_sha256"] != method_sha:
        raise ArtifactValidationError("Proposal experiment is bound to another method.")


def _design_review_binding(
    *,
    proposer_identity: Mapping[str, object],
    reviewer_identity: Mapping[str, object],
    reviewer_receipt_sha256: str,
    issues: Sequence[Mapping[str, object]],
    candidate: Mapping[str, object],
    method: Mapping[str, object],
    experiment: Mapping[str, object],
    evidence_view: Mapping[str, object],
) -> str:
    return build_proposal_design_review_binding(
        proposer_identity=proposer_identity,
        reviewer_identity=reviewer_identity,
        reviewer_receipt_sha256=reviewer_receipt_sha256,
        issues=list(issues),
        candidate=candidate,
        method=method,
        experiment_plan=experiment,
        evidence_view=evidence_view,
    )


class _ProposalSkill:
    adapter_mode = "registered_proposal_design"

    def __init__(self, workspace: ResearchWorkspace) -> None:
        self.workspace = workspace
        self.call_count = 0
        self._bound_model_port: object | None = None
        self._bound_model_role: str | None = None
        self._bound_model_identity: dict[str, str] | None = None

    def _bind_model_port(self, port: object, *, role: str) -> dict[str, str]:
        identity = _model_identity(
            getattr(port, "identity", None), f"Proposal {role} identity"
        )
        self._bound_model_port = port
        self._bound_model_role = role
        self._bound_model_identity = identity
        return identity

    @property
    def skill_spec(self) -> Mapping[str, object]:
        return dict(self._spec)

    @property
    def model_role_binding(self) -> Mapping[str, object] | None:
        values = (
            self._bound_model_port,
            self._bound_model_role,
            self._bound_model_identity,
        )
        if all(value is None for value in values):
            return None
        if any(value is None for value in values):  # pragma: no cover - constructor invariant
            raise ArtifactValidationError("Proposal Skill model binding is incomplete.")
        current = _model_identity(
            getattr(self._bound_model_port, "identity", None),
            f"Proposal {self._bound_model_role} identity",
        )
        if current != self._bound_model_identity:
            raise ArtifactValidationError("Proposal model port identity drifted.")
        return {"role": self._bound_model_role, "identity": current}

    def _model(self) -> object | None:
        return getattr(self._bound_model_port, "model", None)

    def _validated_model_receipt(self, receipt: object) -> dict[str, object]:
        if (
            not isinstance(receipt, Mapping)
            or self._bound_model_port is None
            or self._bound_model_role is None
            or self._bound_model_identity is None
        ):
            raise ArtifactValidationError(
                "Proposal model call requires a bound model receipt."
            )
        current = _model_identity(
            getattr(self._bound_model_port, "identity", None),
            f"Proposal {self._bound_model_role} identity",
        )
        if current != self._bound_model_identity:
            raise ArtifactValidationError("Proposal model port identity drifted.")
        validated = validate_research_model_call(receipt)
        expected_role = f"research_{self._bound_model_role}"
        if (
            validated["role"] != expected_role
            or validated["endpoint_id"] != current["provider_endpoint_id"]
            or validated["configured_model"] != current["model_id"]
            or (validated["response_model"] != current["model_id"]
                and not (callable(getattr(self._model(), 'accepts_response_model', None))
                         and self._model().accepts_response_model(validated['response_model'])))
        ):
            raise ArtifactValidationError(
                "Proposal model receipt identity differs from its bound port."
            )
        return validated

    def _call(self, invocation: Mapping[str, object]) -> dict[str, object]:
        model = self._model()
        if model is not None:
            setattr(model, "last_receipt", None)
            setattr(model, "last_usage", None)
        parsed = validate_skill_invocation(invocation, skill_spec=self._spec)
        self.call_count += 1
        return parsed

    def failed_model_call(self) -> tuple[dict[str, object], dict[str, int]] | None:
        model = self._model()
        receipt = None if model is None else getattr(model, "last_receipt", None)
        usage = None if model is None else getattr(model, "last_usage", None)
        if not isinstance(receipt, Mapping) or not isinstance(usage, Mapping):
            return None
        validated = self._validated_model_receipt(receipt)
        return validated, self._validated_model_usage(validated, usage)

    @staticmethod
    def _validated_model_usage(
        receipt: Mapping[str, object], usage: object
    ) -> dict[str, int]:
        fields = {
            "cost_microusd",
            "executor_calls",
            "model_calls",
            "network_requests",
        }
        if not isinstance(usage, Mapping) or set(usage) != fields:
            raise ArtifactValidationError("Proposal model usage fields are invalid.")
        normalized: dict[str, int] = {}
        for field in sorted(fields):
            value = usage[field]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ArtifactValidationError("Proposal model usage is invalid.")
            normalized[field] = value
        if normalized["executor_calls"] != 1 or normalized["model_calls"] != 1:
            raise ArtifactValidationError("Proposal model usage undercounts its call.")
        if receipt.get("cost_status") == "unpriced_authorized":
            if normalized["cost_microusd"] != 0:
                raise ArtifactValidationError(
                    "Unpriced Proposal model usage cannot assert a known cost."
                )
            return normalized
        receipt_cost = receipt.get("cost_microusd")
        if normalized["cost_microusd"] != receipt_cost:
            raise ArtifactValidationError(
                "Proposal model usage differs from its provider receipt."
            )
        return normalized

    def _write_model_receipt(
        self, receipt: object, usage: object
    ) -> tuple[str, dict[str, int]]:
        validated = self._validated_model_receipt(receipt)
        normalized_usage = self._validated_model_usage(validated, usage)
        reference = self.workspace.write_json(validated)
        return str(reference["sha256"]), normalized_usage

    def _complete(
        self,
        call: Mapping[str, object],
        *,
        reason: str,
        outputs: Mapping[str, object],
        artifacts: Sequence[str],
        usage: Mapping[str, int] | None = None,
        outcome: str = "not_assessed",
    ) -> dict[str, object]:
        return build_skill_result(
            skill_spec=self._spec,
            invocation=call,
            status="completed",
            outcome=outcome,
            failure_class=None,
            reason_code=reason,
            outputs=outputs,
            output_artifact_sha256=sorted(set(artifacts)),
            usage=(
                {
                    "cost_microusd": 0,
                    "executor_calls": 1,
                    "model_calls": 0,
                    "network_requests": 0,
                }
                if usage is None
                else usage
            ),
            created_at=str(call["created_at"]),
        )


class ProblemAnchorSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.proposal.problem-anchor",
            skill_version="v1",
            capability_id=PROBLEM_ANCHOR_CAPABILITY,
            input_schema={"evidence_view_sha256": "sha256", "scope_sha256": "sha256"},
            output_schema={"anchor_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        scope = validate_research_scope(
            self.workspace.read_json(str(call["inputs"]["scope_sha256"]))
        )
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"]))
        )
        anchor = build_problem_anchor(
            research_scope_sha256=_digest(scope),
            evidence_view_sha256=_digest(view),
            research_question=str(scope["topic"]),
            constraints=list(scope["constraints"]),
            non_goals=list(scope["exclude"]),
            success_conditions=[
                (
                    "Produce one source-bound exploratory falsifiable hypothesis"
                    if view["schema_version"] == "edara.proposal-evidence-view/v3"
                    else "Produce one evidence-bound falsifiable hypothesis with explicit open questions"
                    if view["schema_version"] == "edara.proposal-evidence-view/v4"
                    else "Produce one evidence-bound falsifiable hypothesis"
                ),
                "Compile one development-only diagnostic execution card",
            ],
            uncertainties=list(scope["unknowns"]),
        )
        reference = self.workspace.write_json(anchor)
        return self._complete(
            call,
            reason="problem_anchor_bound",
            outputs={"anchor_sha256": reference["sha256"]},
            artifacts=[str(reference["sha256"])],
        )


class HypothesisComposeSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *, rival: bool = False) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self.rival = rival
        capability = HYPOTHESIS_RIVAL_CAPABILITY if rival else HYPOTHESIS_COMPOSE_CAPABILITY
        self._spec = build_skill_spec(
            skill_id=("skill.proposal.hypothesis-rival" if rival else "skill.proposal.hypothesis-compose"),
            skill_version="v1",
            capability_id=capability,
            input_schema={
                "anchor_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
            },
            output_schema={"candidate_sha256": "sha256", "hypothesis_set_sha256": "sha256", "candidate_count": "integer"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        anchor = validate_problem_anchor(
            self.workspace.read_json(str(call["inputs"]["anchor_sha256"]))
        )
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"]))
        )
        prior_set = None
        parent = None
        switching = False
        set_sha = str(call["inputs"]["hypothesis_set_sha256"])
        if set_sha != ZERO_SHA256:
            prior_set = validate_hypothesis_set(self.workspace.read_json(set_sha))
            if prior_set["evidence_view_sha256"] != _digest(view):
                raise ArtifactValidationError("Hypothesis set evidence view drifted.")
            if self.rival:
                switching = prior_set['selected_candidate_id'] is not None
                if len(prior_set["candidates"]) >= 3 and not switching:
                    raise ArtifactValidationError("Hypothesis candidate cap is exhausted.")
                parent = (next(c for c in prior_set['candidates'] if c['candidate_id']==prior_set['selected_candidate_id'])
                          if switching else prior_set['candidates'][-1])
            else:
                raise ArtifactValidationError(
                    "Initial hypothesis composition requires an empty set binding."
                )
        elif self.rival:
            raise ArtifactValidationError("A rival hypothesis requires a parent set.")
        if anchor["evidence_view_sha256"] != _digest(view):
            raise ArtifactValidationError("Problem anchor evidence view drifted.")
        payload, receipt, usage = self.proposer.compose_hypothesis(
            anchor=anchor,
            evidence_view=view,
            parent=parent,
            trigger_reason="rival_explanation_required" if self.rival else "minimum_initial_hypothesis",
        )
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_HYPOTHESIS_MODEL_FIELDS,
                context="Hypothesis proposer output",
            ),
        )
        candidate = validate_generated(
            getattr(self.proposer, "model", None),
            build_hypothesis_candidate,
            revision=1,
            parent_candidate_id=None,
            derivation=(
                None
                if parent is None
                else {
                    "kind": "rival_of",
                    "source_candidate_id": str(parent["candidate_id"]),
                    "source_candidate_sha256": _digest(parent),
                }
            ),
            trigger_reason="rival_explanation_required" if self.rival else "minimum_initial_hypothesis",
            evidence_view_sha256=_digest(view),
            evidence_ids=[item["evidence_id"] for item in view["evidence"]],
            status="draft",
            **payload,
        )
        if switching and build_hypothesis_semantic_fingerprint(candidate)==build_hypothesis_semantic_fingerprint(parent):
            raise ArtifactValidationError('A hypothesis switch must change the scientific candidate.')
        previous = [] if prior_set is None else list(prior_set['candidates'])
        if switching:
            # The prior selected object and its rejection remain immutable in
            # history. The next choice set must not assert two selections.
            previous = [c for c in previous if c['candidate_id'] != prior_set['selected_candidate_id']]
        candidates = previous + [candidate]
        candidate_set = build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=candidates,
            selected_candidate_id=None,
        )
        candidate_ref = self.workspace.write_json(candidate)
        set_ref = self.workspace.write_json(candidate_set)
        artifacts = [
            str(candidate_ref["sha256"]),
            str(set_ref["sha256"]),
            receipt_sha,
        ]
        return self._complete(
            call,
            reason="hypothesis_candidate_composed",
            outputs={"candidate_sha256": candidate_ref["sha256"], "hypothesis_set_sha256": set_ref["sha256"], "candidate_count": len(candidates)},
            artifacts=artifacts,
            usage=usage,
        )


class HypothesisReviseSkill(_ProposalSkill):
    """Revise a rejected hypothesis before method or experiment design exists."""

    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.hypothesis-revise",
            skill_version="v1",
            capability_id=HYPOTHESIS_REVISE_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "hypothesis_review_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
            },
            output_schema={
                "candidate_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
                "candidate_count": "integer",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        candidate = validate_hypothesis_candidate(
            self.workspace.read_json(str(inputs["candidate_sha256"]))
        )
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(inputs["evidence_view_sha256"]))
        )
        review = validate_hypothesis_review(
            self.workspace.read_json(str(inputs["hypothesis_review_sha256"]))
        )
        candidate_set = validate_hypothesis_set(
            self.workspace.read_json(str(inputs["hypothesis_set_sha256"]))
        )
        candidate_sha = _digest(candidate)
        if (
            review["verdict"] == "accepted"
            or review["candidate_sha256"] != candidate_sha
            or review["evidence_view_sha256"] != _digest(view)
            or candidate_set["selected_candidate_id"] != candidate["candidate_id"]
            or candidate_set["evidence_view_sha256"] != _digest(view)
        ):
            raise ArtifactValidationError("Hypothesis revision inputs are stale or cross-bound.")
        exploratory = view['schema_version'] in {
            'edara.proposal-evidence-view/v3',
            'edara.proposal-evidence-view/v4',
        }
        revisable = [
            item for item in review["issues"]
            if exploratory or item["failure_class"] not in {"evidence_gap", "hard_blocker"}
        ]
        if not revisable:
            raise ArtifactValidationError("Hypothesis revision requires a revisable review issue.")
        payload, receipt, usage = self.proposer.revise_hypothesis(
            candidate=candidate,
            evidence_view=view,
            review=review,
        )
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_HYPOTHESIS_MODEL_FIELDS,
                context="Hypothesis revision output",
            ),
        )
        allowed = {
            str(path).removeprefix("/hypothesis/")
            for issue in revisable
            for path in issue["target_paths"]
            if str(path).startswith("/hypothesis/")
        }
        changed = {
            field for field in _HYPOTHESIS_MODEL_FIELDS
            if payload[field] != candidate[field]
        }
        def check_revision():
            if not changed:
                raise ArtifactValidationError("Hypothesis revision must change the rejected candidate.")
            if not exploratory and not changed <= allowed:
                raise ArtifactValidationError("Hypothesis revision must change only review-owned fields.")
        validate_generated(getattr(self.proposer, "model", None), check_revision)
        revised = validate_generated(
            getattr(self.proposer, "model", None),
            build_hypothesis_candidate,
            revision=int(candidate["revision"]) + 1,
            parent_candidate_id=candidate["candidate_id"],
            derivation=candidate["derivation"],
            trigger_reason="hypothesis_review_revision",
            evidence_view_sha256=_digest(view),
            evidence_ids=list(candidate["evidence_ids"]),
            status="revised",
            **payload,
        )
        previous = [
            item for item in candidate_set["candidates"]
            if item["candidate_id"] != candidate["candidate_id"]
        ]
        revised_set = build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=[*previous, revised],
            selected_candidate_id=None,
        )
        candidate_ref = self.workspace.write_json(revised)
        set_ref = self.workspace.write_json(revised_set)
        return self._complete(
            call,
            reason="rejected_hypothesis_revised",
            outputs={
                "candidate_sha256": candidate_ref["sha256"],
                "hypothesis_set_sha256": set_ref["sha256"],
                "candidate_count": len(revised_set["candidates"]),
            },
            artifacts=[candidate_ref["sha256"], set_ref["sha256"], receipt_sha],
            usage=usage,
        )


class HypothesisReviewSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, reviewer: ProposalReviewerPort, proposer_identity: Mapping[str, object]) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.proposer_identity, self.reviewer_identity = _independent_identities(
            proposer_identity, reviewer.identity
        )
        if self._bind_model_port(reviewer, role="reviewer") != self.reviewer_identity:
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.hypothesis-review",
            skill_version="v1",
            capability_id=HYPOTHESIS_REVIEW_CAPABILITY,
            input_schema={"candidate_sha256": "sha256", "evidence_view_sha256": "sha256"},
            output_schema={"accepted": "boolean", "issue_count": "integer", "review_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "gate_rejected", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        view = validate_proposal_evidence_view(self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"])))
        _validate_candidate_evidence(candidate, view)
        if (
            _model_identity(self.reviewer.identity, "Proposal reviewer identity")
            != self.reviewer_identity
        ):
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        payload, receipt, usage = self.reviewer.review_hypothesis(candidate=candidate, evidence_view=view)
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        def validate_review_output():
            if not isinstance(payload, Mapping) or set(payload) != {"issues", "verdict"}:
                raise ArtifactValidationError("Hypothesis reviewer output is invalid.")
            if not isinstance(payload["issues"], list):
                raise ArtifactValidationError("Hypothesis reviewer issues are invalid.")
            mapped_issues = []
            for finding in payload["issues"]:
                issue = _reviewer_finding(
                    finding,
                    candidate_sha256=_digest(candidate),
                    allowed_rules=set(PROPOSAL_HYPOTHESIS_REVIEW_RULES),
                )
                mapped_issues.append(
                    {
                        "rule_id": issue["rule_id"],
                        "failure_class": issue["failure_class"],
                        "target_paths": issue["target_paths"],
                        "evidence_ids": issue["evidence_ids"],
                        "message": issue["message"],
                    }
                )
            _validate_issue_evidence(mapped_issues, view)
            return build_hypothesis_review(
                candidate_sha256=_digest(candidate),
                evidence_view_sha256=_digest(view),
                proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity,
                reviewer_receipt_sha256=receipt_sha,
                verdict=payload["verdict"],
                issues=mapped_issues,
            )
        review = validate_generated(getattr(self.reviewer, "model", None), validate_review_output)
        reference = self.workspace.write_json(review)
        artifacts = [str(reference["sha256"]), receipt_sha]
        return self._complete(
            call,
            reason="hypothesis_independently_reviewed",
            outputs={"accepted": review["verdict"] == "accepted", "issue_count": len(review["issues"]), "review_sha256": reference["sha256"]},
            artifacts=artifacts,
            usage=usage,
            outcome="positive" if review["verdict"] == "accepted" else "inconclusive",
        )


class HypothesisSelectSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.proposal.hypothesis-select",
            skill_version="v1",
            capability_id=HYPOTHESIS_SELECT_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
            },
            output_schema={
                "selected_candidate_sha256": "sha256",
                "selected_hypothesis_set_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        inputs = call["inputs"]
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(inputs["evidence_view_sha256"]))
        )
        candidate = validate_hypothesis_candidate(
            self.workspace.read_json(str(inputs["candidate_sha256"]))
        )
        candidates = validate_hypothesis_set(
            self.workspace.read_json(str(inputs["hypothesis_set_sha256"]))
        )
        if candidates["selected_candidate_id"] is not None:
            raise ArtifactValidationError("HypothesisSet already has a selected candidate.")
        _validate_candidate_evidence(candidate, view)
        if candidates["evidence_view_sha256"] != _digest(view):
            raise ArtifactValidationError("HypothesisSet evidence view drifted.")
        if _digest(candidate) != str(inputs["candidate_sha256"]):
            raise ArtifactValidationError("Hypothesis selection candidate hash differs.")
        selected_source = next(
            (
                item
                for item in candidates["candidates"]
                if item["candidate_id"] == candidate["candidate_id"]
            ),
            None,
        )
        if selected_source is None:
            raise ArtifactValidationError("Hypothesis selection candidate is not in the set.")
        if _digest(selected_source) != _digest(candidate):
            raise ArtifactValidationError(
                "Hypothesis selection candidate differs from its bound set member."
            )

        selected_body = {
            key: value
            for key, value in candidate.items()
            if key
            not in {
                "candidate_id",
                "parent_candidate_id",
                "revision",
                "schema_version",
                "status",
                "trigger_reason",
            }
        }
        selected = build_hypothesis_candidate(
            **selected_body,
            revision=int(candidate["revision"]) + 1,
            parent_candidate_id=candidate["candidate_id"],
            trigger_reason="hypothesis_selected",
            status="selected",
        )
        if build_hypothesis_semantic_fingerprint(selected) != build_hypothesis_semantic_fingerprint(candidate):
            raise ArtifactValidationError(
                "Hypothesis selection changed the candidate semantics."
            )
        selected_candidates = [
            selected if item["candidate_id"] == candidate["candidate_id"] else item
            for item in candidates["candidates"]
        ]
        selected_set = build_hypothesis_set(
            evidence_view_sha256=_digest(view),
            candidates=selected_candidates,
            selected_candidate_id=selected["candidate_id"],
        )
        selected_ref = self.workspace.write_json(selected)
        set_ref = self.workspace.write_json(selected_set)
        return self._complete(
            call,
            reason="hypothesis_candidate_selected",
            outputs={
                "selected_candidate_sha256": selected_ref["sha256"],
                "selected_hypothesis_set_sha256": set_ref["sha256"],
            },
            artifacts=[str(selected_ref["sha256"]), str(set_ref["sha256"])],
        )


class MethodDesignSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *, joint_review=False) -> None:
        super().__init__(workspace)
        self.joint_review = joint_review
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.method-design",
            skill_version="v2" if joint_review else "v1",
            capability_id=METHOD_DESIGN_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
                **({} if joint_review else {"hypothesis_review_sha256": "sha256"}),
            },
            output_schema={"method_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        view = validate_proposal_evidence_view(self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"])))
        hypothesis_set = validate_hypothesis_set(
            self.workspace.read_json(str(call["inputs"]["hypothesis_set_sha256"]))
        )
        if self.joint_review:
            if (view['schema_version'] not in {
                    'edara.proposal-evidence-view/v2',
                    'edara.proposal-evidence-view/v3',
                    'edara.proposal-evidence-view/v4',
                }
                    or candidate['status'] != 'selected'
                    or hypothesis_set['selected_candidate_id'] != candidate['candidate_id']
                    or hypothesis_set['evidence_view_sha256'] != _digest(view)):
                raise ArtifactValidationError('Joint method draft requires the selected exploratory candidate.')
            _validate_candidate_evidence(candidate, view)
            return self._design(call, candidate, view)
        review = validate_hypothesis_review(
            self.workspace.read_json(str(call["inputs"]["hypothesis_review_sha256"]))
        )
        _validate_candidate_evidence(candidate, view)
        review_identities = validate_proposal_role_identities(
            proposer_identity=review["proposer_identity"],
            reviewer_identity=review["reviewer_identity"],
        )
        _validate_bound_reviewer_receipt(
            self.workspace,
            review["reviewer_receipt_sha256"],
            review_identities["reviewer"],
        )
        if (
            candidate["status"] != "selected"
            or hypothesis_set["selected_candidate_id"] != candidate["candidate_id"]
            or hypothesis_set["evidence_view_sha256"] != _digest(view)
            or review["verdict"] != "accepted"
            or review["candidate_sha256"] != _digest(candidate)
            or review["evidence_view_sha256"] != _digest(view)
            or review["proposer_identity"]
            != _model_identity(self.proposer.identity, "Proposal proposer identity")
        ):
            raise ArtifactValidationError(
                "Method design requires the selected, accepted hypothesis binding."
            )
        return self._design(call, candidate, view)

    def _design(self, call, candidate, view):
        payload, receipt, usage = self.proposer.design_method(candidate=candidate, evidence_view=view)
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_METHOD_MODEL_FIELDS,
                context="Method proposer output",
            ),
        )
        method = validate_generated(
            getattr(self.proposer, "model", None),
            build_method_design,
            candidate_sha256=_digest(candidate),
            evidence_view_sha256=_digest(view),
            evidence_ids=list(candidate["evidence_ids"]),
            **payload,
        )
        reference = self.workspace.write_json(method)
        artifacts = [str(reference["sha256"]), receipt_sha]
        return self._complete(call, reason="minimum_method_designed", outputs={"method_sha256": reference["sha256"]}, artifacts=artifacts, usage=usage)


class MinimumExperimentDesignSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *,
                 joint_review=False, grouped=False, separated=False,
                 subject_api_catalog=()) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.subject_api_catalog = tuple(dict(item) for item in subject_api_catalog)
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.minimum-experiment",
            skill_version="v5" if separated else "v4" if grouped else "v3" if joint_review else "v2",
            capability_id=EXPERIMENT_DESIGN_CAPABILITY,
            input_schema={"candidate_sha256": "sha256", "evidence_view_sha256": "sha256",
                          "method_sha256": "sha256", "feedback_decision_sha256": "sha256",
                          "implementation_review_sha256": "sha256",
                          **({"resource_preparation_sha256": "sha256"} if joint_review else {}),
                          **({'measurement_review_sha256':'sha256'} if grouped else {}),
                          **({'definition_review_sha256':'sha256'} if separated else {})},
            output_schema={"experiment_plan_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        method = validate_method_design(self.workspace.read_json(str(call["inputs"]["method_sha256"])))
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"]))
        )
        _validate_candidate_evidence(candidate, view)
        if (
            method["candidate_sha256"] != _digest(candidate)
            or method["evidence_view_sha256"] != _digest(view)
            or not set(method["evidence_ids"]) <= set(candidate["evidence_ids"])
        ):
            raise ArtifactValidationError("Experiment method binding is invalid.")
        feedback = None
        feedback_sha = str(call["inputs"]["feedback_decision_sha256"])
        implementation_review_sha = str(call["inputs"]["implementation_review_sha256"])
        resource_sha = str(call["inputs"].get("resource_preparation_sha256", ZERO_SHA256))
        measurement_sha=str(call['inputs'].get('measurement_review_sha256',ZERO_SHA256))
        definition_sha=str(call['inputs'].get('definition_review_sha256',ZERO_SHA256))
        if sum(x != ZERO_SHA256 for x in (feedback_sha, implementation_review_sha, resource_sha, measurement_sha, definition_sha)) > 1:
            raise ArtifactValidationError("Experiment redesign accepts one feedback source at a time.")
        if feedback_sha != ZERO_SHA256:
            from .experiment_cycle import validate_feedback_decision
            feedback = validate_feedback_decision(self.workspace.read_json(feedback_sha))
            if feedback["action"] not in {"revise_proposal", "expand_experiment"}:
                raise ArtifactValidationError("Experiment redesign feedback action is invalid.")
        elif implementation_review_sha != ZERO_SHA256:
            from .experiment_cycle import validate_implementation_review
            from .proposal_contracts import validate_complete_execution_card
            review = validate_implementation_review(
                self.workspace.read_json(implementation_review_sha)
            )
            scientific_issues = [
                dict(item) for item in review["issues"] if item["scientific_change"]
            ]
            if review["verdict"] != "revision_required" or not scientific_issues:
                raise ArtifactValidationError(
                    "Experiment redesign requires a scientific implementation-review issue."
                )
            card = validate_complete_execution_card(
                self.workspace.read_json(str(review["execution_card_sha256"]))
            )
            prior_experiment = validate_experiment_plan(
                self.workspace.read_json(card["experiment_plan_sha256"])
            )
            if (
                card["experiment_plan_sha256"] != _digest(prior_experiment)
                or card["method_sha256"] != _digest(method)
                or card["candidate_sha256"] != _digest(candidate)
            ):
                raise ArtifactValidationError(
                    "Implementation review does not bind the experiment being redesigned."
                )
            feedback = {
                "source": "implementation_review",
                "implementation_review_sha256": implementation_review_sha,
                "target_problem": scientific_issues[0]["message"],
                "issues": scientific_issues,
                "execution_card": card,
                "previous_experiment": prior_experiment,
            }
        elif definition_sha != ZERO_SHA256:
            from .experiment_qualification import validate_definition_review
            review=validate_definition_review(self.workspace.read_json(definition_sha))
            card=validate_execution_card(self.workspace.read_json(review['execution_card_sha256']))
            if (review['verdict']!='design_revision_required' or card['method_sha256']!=_digest(method)
                    or card['candidate_sha256']!=_digest(candidate)):
                raise ArtifactValidationError('Definition feedback does not bind the scientific design being revised.')
            feedback=dict(source='measurement_definition_review',definition_review=review,
                previous_experiment=self.workspace.read_json(card['experiment_plan_sha256']),
                measurement_plan=self.workspace.read_json(review['measurement_plan_sha256']),
                target_problem='Resolve the bound scientific ambiguity; preserve unchanged scientific conditions and submit the revised design to independent review.')
        elif measurement_sha != ZERO_SHA256:
            from .grouped_measurements import validate_measurement_review
            review=validate_measurement_review(self.workspace.read_json(measurement_sha))
            card=validate_execution_card(self.workspace.read_json(review['execution_card_sha256']))
            if (review['verdict']!='design_revision_required' or card['method_sha256']!=_digest(method)
                    or card['candidate_sha256']!=_digest(candidate)):
                raise ArtifactValidationError('Measurement feedback does not bind the scientific design being revised.')
            feedback=dict(source='measurement_review',measurement_review=review,
                previous_experiment=self.workspace.read_json(card['experiment_plan_sha256']),
                measurement_plan=self.workspace.read_json(review['measurement_plan_sha256']),
                target_problem='Resolve the stated scientific ambiguity without silently changing the method. If the method itself needs change, explicitly report it for joint design revision.')
        elif resource_sha != ZERO_SHA256:
            from .experiment_resources import validate_resource_preparation
            preparation = validate_resource_preparation(self.workspace.read_json(resource_sha))
            card = validate_execution_card(self.workspace.read_json(preparation['execution_card_sha256']))
            if (preparation['status'] != 'resources_pending'
                    or card['method_sha256'] != _digest(method)
                    or card['candidate_sha256'] != _digest(candidate)):
                raise ArtifactValidationError('Resource feedback does not bind the current design.')
            feedback = dict(source='resource_preparation', resource_preparation=preparation,
                execution_card=card, previous_experiment=self.workspace.read_json(card['experiment_plan_sha256']),
                target_problem='Required resources are unavailable. Revise the experiment within the stated method, '
                               'preserve interpretation limits, and submit the new design for independent review.')
        payload, receipt, usage = self.proposer.design_experiment(
            candidate=candidate, method=method, feedback=feedback,
            subject_api_catalog=self.subject_api_catalog,
        )
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_EXPERIMENT_MODEL_REQUIRED_FIELDS,
                optional=_EXPERIMENT_MODEL_OPTIONAL_FIELDS,
                context="Experiment proposer output",
            ),
        )
        plan = validate_generated(
            getattr(self.proposer, "model", None),
            build_complete_experiment_plan,
            candidate_sha256=_digest(candidate),
            method_sha256=_digest(method),
            **payload,
        )
        reference = self.workspace.write_json(plan)
        artifacts = [str(reference["sha256"]), receipt_sha]
        return self._complete(call, reason="minimum_experiment_designed", outputs={"experiment_plan_sha256": reference["sha256"]}, artifacts=artifacts, usage=usage)


class ProposalDesignReviewSkill(_ProposalSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        reviewer: ProposalReviewerPort,
        proposer_identity: Mapping[str, object],
    ) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.proposer_identity, self.reviewer_identity = _independent_identities(
            proposer_identity, reviewer.identity
        )
        if self._bind_model_port(reviewer, role="reviewer") != self.reviewer_identity:
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.design-review",
            skill_version="v1",
            capability_id=DESIGN_REVIEW_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "experiment_plan_sha256": "sha256",
                "hypothesis_review_sha256": "sha256",
                "method_sha256": "sha256",
                "previous_review_budget_sha256": "sha256",
            },
            output_schema={
                "accepted": "boolean",
                "issue_count": "integer",
                "ledger_sha256": "sha256",
                "review_budget_sha256": "sha256",
            },
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "gate_rejected", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        method = validate_method_design(self.workspace.read_json(str(call["inputs"]["method_sha256"])))
        experiment = validate_experiment_plan(self.workspace.read_json(str(call["inputs"]["experiment_plan_sha256"])))
        view = validate_proposal_evidence_view(self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"])))
        _validate_design_chain(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        if (
            _model_identity(self.reviewer.identity, "Proposal reviewer identity")
            != self.reviewer_identity
        ):
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        drafts, receipt, usage = self.reviewer.review_design(candidate=candidate, method=method, experiment=experiment, evidence_view=view)
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        def validate_review_output():
            if not isinstance(drafts, Sequence) or isinstance(drafts, (str, bytes)):
                raise ArtifactValidationError("Proposal reviewer findings are invalid.")
            issues = [
                _reviewer_finding(item, candidate_sha256=_digest(candidate))
                for item in drafts
            ]
            _validate_issue_evidence(issues, view)
            review_binding = _design_review_binding(
                proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity,
                reviewer_receipt_sha256=receipt_sha,
                issues=issues,
                candidate=candidate,
                method=method,
                experiment=experiment,
                evidence_view=view,
            )
            return build_proposal_issue_ledger(
                candidate_sha256=_digest(candidate),
                review_sha256=review_binding,
                proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity,
                reviewer_receipt_sha256=receipt_sha,
                issues=issues,
            )
        ledger = validate_generated(getattr(self.reviewer, "model", None), validate_review_output)
        issues = ledger["issues"]
        reference = self.workspace.write_json(ledger)
        previous_budget_sha = str(call["inputs"]["previous_review_budget_sha256"])
        if previous_budget_sha == ZERO_SHA256:
            previous_round = 0
            previous_fingerprints: set[str] = set()
            previous_open = 0
        else:
            previous_budget = validate_proposal_review_budget(
                self.workspace.read_json(previous_budget_sha)
            )
            previous_round = int(previous_budget["design_review_round"])
            previous_fingerprints = set(previous_budget["issue_fingerprints"])
            previous_open = int(previous_budget["open_issue_count"])
        open_issues = [item for item in issues if item["status"] == "open"]
        fingerprints = {
            _proposal_issue_fingerprint(item) for item in open_issues
        }
        round_number = previous_round + 1
        resolved_count = len(previous_fingerprints - fingerprints)
        new_count = len(fingerprints - previous_fingerprints)
        revision_budget_exhausted = round_number >= 2 and any(
            item["required_action"] != "request_evidence"
            for item in open_issues
        )
        review_budget = build_proposal_review_budget(
            previous_budget_sha256=previous_budget_sha,
            candidate_sha256=_digest(candidate),
            hypothesis_review_sha256=str(
                call["inputs"]["hypothesis_review_sha256"]
            ),
            design_review_round=round_number,
            ledger_sha256=_digest(ledger),
            reviewer_receipt_sha256=receipt_sha,
            issue_fingerprints=sorted(fingerprints),
            previous_open_issue_count=previous_open,
            open_issue_count=len(open_issues),
            resolved_issue_count=resolved_count,
            new_issue_count=new_count,
            issue_delta=len(open_issues) - previous_open,
            revision_budget_exhausted=revision_budget_exhausted,
        )
        budget_reference = self.workspace.write_json(review_budget)
        artifacts = [
            str(reference["sha256"]),
            str(budget_reference["sha256"]),
            receipt_sha,
        ]
        return self._complete(
            call,
            reason="proposal_design_independently_reviewed",
            outputs={
                "accepted": not issues,
                "issue_count": len(issues),
                "ledger_sha256": reference["sha256"],
                "review_budget_sha256": budget_reference["sha256"],
            },
            artifacts=artifacts,
            usage=usage,
            outcome="positive" if not issues else "inconclusive",
        )


def _replace_top_level(document: dict[str, object], path: str, value: object, prefix: str) -> None:
    expected = f"/{prefix}/"
    if not path.startswith(expected) or "/" in path[len(expected) :]:
        raise ArtifactValidationError("Proposal revision path is not a top-level allowed field.")
    field = path[len(expected) :]
    if field not in document:
        raise ArtifactValidationError("Proposal revision targets an unknown field.")
    document[field] = value


class ProposalDesignReviseSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *, joint_review=False) -> None:
        super().__init__(workspace)
        self.joint_review = joint_review
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.design-revise",
            skill_version="v2" if joint_review else "v1",
            capability_id=DESIGN_REVISE_CAPABILITY,
            input_schema={"candidate_sha256": "sha256", "evidence_view_sha256": "sha256", "experiment_plan_sha256": "sha256", "ledger_sha256": "sha256", "method_sha256": "sha256", "strategy_code": "integer"},
            output_schema={"ledger_sha256": "sha256", "revised_candidate_sha256": "sha256", "revised_experiment_sha256": "sha256", "revised_method_sha256": "sha256", "revision_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        method = validate_method_design(self.workspace.read_json(str(call["inputs"]["method_sha256"])))
        experiment = validate_experiment_plan(self.workspace.read_json(str(call["inputs"]["experiment_plan_sha256"])))
        ledger = validate_proposal_issue_ledger(self.workspace.read_json(str(call["inputs"]["ledger_sha256"])))
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"]))
        )
        _validate_design_chain(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        proposer_identity = _model_identity(
            self.proposer.identity, "Proposal proposer identity"
        )
        role_identities = validate_proposal_role_identities(
            proposer_identity=proposer_identity,
            reviewer_identity=ledger["reviewer_identity"],
        )
        _validate_bound_reviewer_receipt(
            self.workspace,
            ledger["reviewer_receipt_sha256"],
            role_identities["reviewer"],
        )
        expected_review_sha = _design_review_binding(
            proposer_identity=role_identities["proposer"],
            reviewer_identity=role_identities["reviewer"],
            reviewer_receipt_sha256=str(ledger["reviewer_receipt_sha256"]),
            issues=ledger["issues"],
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        if (
            ledger["candidate_sha256"] != _digest(candidate)
            or ledger["proposer_identity"] != self.proposer_identity
            or proposer_identity != self.proposer_identity
            or ledger["review_sha256"] != expected_review_sha
        ):
            raise ArtifactValidationError(
                "Proposal revision ledger is stale or cross-bound."
            )
        strategy_code = int(call["inputs"]["strategy_code"])
        strategies = {
            0: ("narrow_hypothesis", "/hypothesis/"),
            1: ("revise_method", "/method/"),
            2: ("revise_experiment", "/experiment/"),
        }
        if strategy_code not in strategies:
            raise ArtifactValidationError("Proposal revision strategy is invalid.")
        strategy, target_prefix = strategies[strategy_code]
        if self.joint_review:
            from .exploration_design import revise_linked_design
            from .output_feedback import validate_generated
            issues = [item for item in ledger['issues'] if item['status'] == 'open']
            if not issues:
                raise ArtifactValidationError('Linked revision requires actual open issues.')
            payload, receipt, usage = self.proposer.revise_linked(
                candidate=candidate, method=method, experiment=experiment,
                issues=issues, strategy=strategy)
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
            revision, revised = validate_generated(getattr(self.proposer, 'model', None),
                revise_linked_design, candidate=candidate, method=method, experiment=experiment,
                payload=payload, issues=issues)
            _validate_design_chain(candidate=revised['hypothesis'], method=revised['method'],
                                   experiment=revised['experiment'], evidence_view=view)
            artifacts = [revision, revised['hypothesis'], revised['method'], revised['experiment'], ledger]
            refs = [self.workspace.write_json(item)['sha256'] for item in artifacts]
            # The original ledger is preserved unchanged; it does not review the new design.
            return self._complete(call, reason='linked_design_revision_prepared', outputs=dict(
                revision_sha256=refs[0], revised_candidate_sha256=refs[1], revised_method_sha256=refs[2],
                revised_experiment_sha256=refs[3], ledger_sha256=refs[4]),
                artifacts=[*refs, receipt_sha], usage=usage)
        open_issues = [
            item
            for item in ledger["issues"]
            if item["status"] == "open"
            and item["required_action"] == "revise"
            and any(str(path).startswith(target_prefix) for path in item["target_paths"])
        ]
        if not open_issues:
            raise ArtifactValidationError(
                "Proposal revision requires an open issue owned by its strategy."
            )
        operations, receipt, usage = self.proposer.revise(
            candidate=candidate,
            method=method,
            experiment=experiment,
            issues=open_issues,
            strategy=strategy,
        )
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        allowed = {path for issue in open_issues for path in issue["target_paths"]}
        def validate_operations():
            normalized = _exact_revision_operations(operations)
            if any(item["path"] not in allowed for item in normalized):
                raise ArtifactValidationError("Proposal revision exceeds the issue-owned surface.")
            return normalized
        operations = validate_generated(
            getattr(self.proposer, "model", None), validate_operations
        )
        revision = build_proposal_revision(issue_ids=[item["issue_id"] for item in open_issues], base_candidate_sha256=_digest(candidate), base_method_sha256=_digest(method), base_experiment_sha256=_digest(experiment), operations=operations)

        candidate_body = {key: value for key, value in candidate.items() if key not in {"candidate_id", "schema_version"}}
        method_body = {key: value for key, value in method.items() if key not in {"method_id", "schema_version"}}
        experiment_body = {key: value for key, value in experiment.items() if key not in {"plan_id", "schema_version"}}
        for operation in revision["operations"]:
            path = str(operation["path"])
            if path.startswith("/hypothesis/"):
                _replace_top_level(candidate_body, path, operation["value"], "hypothesis")
            elif path.startswith("/method/"):
                _replace_top_level(method_body, path, operation["value"], "method")
            elif path.startswith("/experiment/"):
                _replace_top_level(experiment_body, path, operation["value"], "experiment")
            else:
                raise ArtifactValidationError("Proposal revision target namespace is invalid.")
        hypothesis_changed = any(
            str(operation["path"]).startswith("/hypothesis/")
            for operation in revision["operations"]
        )
        method_changed = any(
            str(operation["path"]).startswith("/method/")
            for operation in revision["operations"]
        )
        if hypothesis_changed:
            candidate_body.update({"revision": int(candidate["revision"]) + 1, "parent_candidate_id": candidate["candidate_id"], "trigger_reason": "issue_bound_revision", "status": "revised"})
            revised_candidate = validate_generated(
                getattr(self.proposer, "model", None),
                build_hypothesis_candidate,
                **candidate_body,
            )
        else:
            revised_candidate = candidate
        if hypothesis_changed or method_changed:
            method_body["candidate_sha256"] = _digest(revised_candidate)
            revised_method = validate_generated(
                getattr(self.proposer, "model", None),
                build_method_design,
                **method_body,
            )
        else:
            revised_method = method
        experiment_body["candidate_sha256"] = _digest(revised_candidate)
        experiment_body["method_sha256"] = _digest(revised_method)
        experiment_builder = (
            build_complete_experiment_plan
            if experiment["schema_version"] == "edara.minimum-experiment-plan/v2"
            else build_minimum_experiment_plan
        )
        revised_experiment = validate_generated(
            getattr(self.proposer, "model", None),
            experiment_builder,
            **experiment_body,
        )
        pending_issues = [
            {
                **build_proposal_issue(
                    rule_id=str(item["rule_id"]),
                    failure_class=str(item["failure_class"]),
                    owner_path=str(item["owner_path"]),
                    target_paths=list(item["target_paths"]),
                    evidence_ids=list(item["evidence_ids"]),
                    candidate_sha256=_digest(revised_candidate),
                    message=str(item["message"]),
                    required_action=str(item["required_action"]),
                ),
                "status": item["status"],
            }
            for item in ledger["issues"]
        ]
        pending_review_sha = _design_review_binding(
            proposer_identity=ledger["proposer_identity"],
            reviewer_identity=ledger["reviewer_identity"],
            reviewer_receipt_sha256=str(ledger["reviewer_receipt_sha256"]),
            issues=pending_issues,
            candidate=revised_candidate,
            method=revised_method,
            experiment=revised_experiment,
            evidence_view=view,
        )
        pending_ledger = build_proposal_issue_ledger(
            candidate_sha256=_digest(revised_candidate),
            review_sha256=pending_review_sha,
            proposer_identity=ledger["proposer_identity"],
            reviewer_identity=ledger["reviewer_identity"],
            reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
            issues=pending_issues,
        )
        references = [self.workspace.write_json(item) for item in (revision, revised_candidate, revised_method, revised_experiment, pending_ledger)]
        artifacts = [str(item["sha256"]) for item in references] + [receipt_sha]
        if hypothesis_changed and view['schema_version'] == 'edara.proposal-evidence-view/v2':
            # The native successor selects and independently reviews the revised
            # candidate. The old selected set remains historical evidence.
            revised_set = build_hypothesis_set(evidence_view_sha256=_digest(view),
                candidates=[revised_candidate],selected_candidate_id=None)
            artifacts.append(str(self.workspace.write_json(revised_set)['sha256']))
        return self._complete(call, reason="proposal_issue_scoped_revision_applied", outputs={"revision_sha256": references[0]["sha256"], "revised_candidate_sha256": references[1]["sha256"], "revised_method_sha256": references[2]["sha256"], "revised_experiment_sha256": references[3]["sha256"], "ledger_sha256": references[4]["sha256"]}, artifacts=artifacts, usage=usage)


class ExecutionCardCompileSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.proposal.execution-card",
            skill_version="v2",
            capability_id=EXECUTION_CARD_CAPABILITY,
            input_schema={"candidate_sha256": "sha256", "evidence_view_sha256": "sha256", "experiment_plan_sha256": "sha256", "method_sha256": "sha256"},
            output_schema={"execution_card_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        method = validate_method_design(self.workspace.read_json(str(call["inputs"]["method_sha256"])))
        experiment = validate_experiment_plan(self.workspace.read_json(str(call["inputs"]["experiment_plan_sha256"])))
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"]))
        )
        _validate_design_chain(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        card = (
            compile_complete_execution_card(candidate_sha256=_digest(candidate), method_sha256=_digest(method), evidence_view_sha256=_digest(view), experiment_plan=experiment)
            if experiment["schema_version"] == "edara.minimum-experiment-plan/v2"
            else compile_diagnostic_execution_card(candidate_sha256=_digest(candidate), method_sha256=_digest(method), evidence_view_sha256=_digest(view), experiment_plan=experiment)
        )
        reference = self.workspace.write_json(card)
        return self._complete(call, reason="diagnostic_execution_card_compiled", outputs={"execution_card_sha256": reference["sha256"]}, artifacts=[str(reference["sha256"])])


class ProposalAdjudicateSkill(_ProposalSkill):
    """Bound the scientific revision cycle and freeze a diagnostic route."""

    def __init__(
        self,
        workspace: ResearchWorkspace,
        reviewer: ProposalReviewerPort,
        proposer_identity: Mapping[str, object],
    ) -> None:
        super().__init__(workspace)
        self.reviewer = reviewer
        self.proposer_identity, self.reviewer_identity = _independent_identities(
            proposer_identity, reviewer.identity
        )
        if self._bind_model_port(reviewer, role="reviewer") != self.reviewer_identity:
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.adjudicate",
            skill_version="v1",
            capability_id=PROPOSAL_ADJUDICATE_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "experiment_plan_sha256": "sha256",
                "ledger_sha256": "sha256",
                "method_sha256": "sha256",
                "review_budget_sha256": "sha256",
            },
            output_schema={
                "adjudication_sha256": "sha256",
                "diagnostic_experiment_sha256": "sha256",
            },
            required_permissions=[
                "filesystem_read",
                "filesystem_write",
                "model_calls",
            ],
            evidence_requirement="independent_evaluator",
            failure_classes=[
                "budget_exhausted",
                "gate_rejected",
                "harness_failure",
                "plan_error",
                "resource_unavailable",
            ],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate_sha = str(call["inputs"]["candidate_sha256"])
        method_sha = str(call["inputs"]["method_sha256"])
        experiment_sha = str(call["inputs"]["experiment_plan_sha256"])
        ledger_sha = str(call["inputs"]["ledger_sha256"])
        budget_sha = str(call["inputs"]["review_budget_sha256"])
        evidence_sha = str(call["inputs"]["evidence_view_sha256"])
        candidate = validate_hypothesis_candidate(self.workspace.read_json(candidate_sha))
        method = validate_method_design(self.workspace.read_json(method_sha))
        experiment = validate_experiment_plan(self.workspace.read_json(experiment_sha))
        ledger = validate_proposal_issue_ledger(self.workspace.read_json(ledger_sha))
        budget = validate_proposal_review_budget(self.workspace.read_json(budget_sha))
        view = validate_proposal_evidence_view(self.workspace.read_json(evidence_sha))
        _validate_design_chain(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        if (
            ledger["candidate_sha256"] != _digest(candidate)
            or budget["ledger_sha256"] != _digest(ledger)
            or budget["candidate_sha256"] != _digest(candidate)
        ):
            raise ArtifactValidationError(
                "Proposal adjudication review budget is stale or cross-bound."
            )
        if budget["revision_budget_exhausted"] is not True:
            raise ArtifactValidationError(
                "Proposal adjudication requires the exhausted review budget."
            )
        identities = validate_proposal_role_identities(
            proposer_identity=self.proposer_identity,
            reviewer_identity=self.reviewer_identity,
        )
        if (
            ledger["proposer_identity"] != identities["proposer"]
            or ledger["reviewer_identity"] != identities["reviewer"]
            or budget["reviewer_receipt_sha256"]
            != ledger["reviewer_receipt_sha256"]
        ):
            raise ArtifactValidationError(
                "Proposal adjudication reviewer role binding differs."
            )
        _validate_bound_reviewer_receipt(
            self.workspace,
            ledger["reviewer_receipt_sha256"],
            identities["reviewer"],
        )
        if (
            _model_identity(self.reviewer.identity, "Proposal reviewer identity")
            != self.reviewer_identity
        ):
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        payload, receipt, usage = self.reviewer.adjudicate(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
            ledger=ledger,
            review_budget=budget,
        )
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated

        payload = validate_generated(
            getattr(self.reviewer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=frozenset({"decision", "limitations", "reason_code"}),
                context="Proposal adjudicator output",
            ),
        )
        decision = str(payload["decision"])
        if decision not in {
            "accept_limited",
            "resource_pending",
            "stop_to_paper",
            "hard_block",
        }:
            raise ArtifactValidationError(
                "Proposal adjudicator decision is invalid."
            )
        issues = [item for item in ledger["issues"] if item["status"] == "open"]
        classes = {str(item["failure_class"]) for item in issues}
        if not issues and decision != "accept_limited":
            raise ArtifactValidationError(
                "Proposal adjudicator cannot block a review without open issues."
            )
        if "hard_blocker" in classes and decision != "hard_block":
            raise ArtifactValidationError(
                "Proposal adjudicator cannot downgrade a hard blocker."
            )
        if classes and classes <= {"acquisition_required"} and decision != "resource_pending":
            raise ArtifactValidationError(
                "Proposal adjudicator must preserve an acquisition-only block."
            )
        if decision == "resource_pending" and classes - {"acquisition_required"}:
            raise ArtifactValidationError(
                "Proposal adjudicator cannot route substantive issues as resources."
            )
        if decision == "hard_block" and "hard_blocker" not in classes:
            raise ArtifactValidationError(
                "Proposal adjudicator requires a reviewed hard blocker."
            )
        fingerprints = sorted(_proposal_issue_fingerprint(item) for item in issues)
        if decision == "accept_limited":
            body = {
                key: value
                for key, value in experiment.items()
                if key not in {"plan_id", "schema_version"}
            }
            body.update(
                claim=(
                    "This is a bounded execution diagnostic. It records whether the "
                    "frozen procedure runs and produces independently recomputable "
                    "measurements; it does not test the original directional hypothesis."
                ),
                success_rule=(
                    "Valid execution requires all frozen conditions and replicates to "
                    "complete and the independent recomputation to match the raw "
                    "measurements within the frozen tolerance."
                ),
                failure_interpretation=(
                    "Execution is invalid if required outputs, raw responses, coverage "
                    "or independent recomputation are missing. This is not a scientific "
                    "falsification of the original hypothesis."
                ),
            )
            if experiment["schema_version"] == COMPLETE_EXPERIMENT_PLAN_SCHEMA:
                body["inconclusive_interpretation"] = (
                    "The original mechanism and directional hypothesis remain unresolved; "
                    "any observed difference is exploratory and cannot support a claim."
                )
            diagnostic = (
                build_complete_experiment_plan(**body)
                if experiment["schema_version"] == COMPLETE_EXPERIMENT_PLAN_SCHEMA
                else build_minimum_experiment_plan(**body)
            )
        elif decision == "resource_pending":
            diagnostic = experiment
        else:
            diagnostic = None
        diagnostic_sha = (
            ZERO_SHA256
            if diagnostic is None
            else str(self.workspace.write_json(diagnostic)["sha256"])
        )
        adjudication = build_proposal_adjudication(
            candidate_sha256=_digest(candidate),
            method_sha256=_digest(method),
            experiment_plan_sha256=_digest(experiment),
            diagnostic_experiment_sha256=diagnostic_sha,
            ledger_sha256=_digest(ledger),
            review_budget_sha256=budget_sha,
            decision=decision,
            reason_code=str(payload["reason_code"]),
            issue_fingerprints=fingerprints,
            limitations=payload["limitations"],
            reviewer_identity=self.reviewer_identity,
            reviewer_receipt_sha256=receipt_sha,
        )
        adjudication_ref = self.workspace.write_json(adjudication)
        artifacts = [str(adjudication_ref["sha256"]), receipt_sha]
        if diagnostic_sha != ZERO_SHA256:
            artifacts.append(diagnostic_sha)
        return self._complete(
            call,
            reason="proposal_adjudicated",
            outputs={
                "adjudication_sha256": adjudication_ref["sha256"],
                "diagnostic_experiment_sha256": diagnostic_sha,
            },
            artifacts=artifacts,
            usage=usage,
            outcome="positive" if decision != "hard_block" else "negative",
        )


class ExperimentResourcePrepareSkill(_ProposalSkill):
    """Resolve and acquire the assets declared by one complete execution card."""

    def __init__(self, workspace: ResearchWorkspace, *, resource_root: Path,
                 local_catalog: Mapping[str, Path] | None = None, fetcher=None,
                 max_asset_bytes: int = 4 * 1024 * 1024 * 1024, environment=None,
                 supplied_resources=None) -> None:
        super().__init__(workspace)
        self.resource_root = Path(resource_root)
        self.local_catalog = dict(local_catalog or {})
        self.fetcher = fetcher
        self.max_asset_bytes = max_asset_bytes
        self.environment = environment
        self.supplied_resources = supplied_resources
        self._spec = build_skill_spec(
            skill_id="skill.experiment.resource-prepare", skill_version="v2" if environment is not None else "v1",
            capability_id=RESOURCE_PREPARE_CAPABILITY,
            input_schema={"execution_card_sha256": "sha256"},
            output_schema={"preparation_sha256": "sha256", "ready_for_coding": "boolean", "pending_count": "integer"},
            required_permissions=["filesystem_read", "filesystem_write", "network"],
            evidence_requirement="independent_evaluator",
            failure_classes=["harness_failure", "permission_denied", "plan_error", "resource_unavailable"],
            idempotency="content_hash", compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        card_sha = str(call["inputs"]["execution_card_sha256"])
        card = validate_execution_card(self.workspace.read_json(card_sha))
        if card["schema_version"] != "edara.diagnostic-execution-card/v2":
            raise ArtifactValidationError("Resource preparation requires a complete v2 execution card.")
        if _digest(card) != card_sha:
            raise ArtifactValidationError("Resource preparation card identity differs from its bytes.")
        catalog = dict(self.local_catalog)
        if self.supplied_resources is not None:
            supplied = self.supplied_resources(card_sha, call["source_state_ref"])
            if not isinstance(supplied, Mapping):
                raise ArtifactValidationError("Registered resource catalog is invalid.")
            catalog.update(dict(supplied))
        preparation = prepare_experiment_resources(
            card=card, execution_card_sha256=card_sha,
            source_state_ref=call["source_state_ref"], resource_root=self.resource_root,
            local_catalog=catalog, fetcher=self.fetcher,
            max_asset_bytes=self.max_asset_bytes, environment=self.environment,
        )
        reference = self.workspace.write_json(preparation)
        pending = sum(item["status"] in {"needs_user", "unavailable"}
                      for item in preparation["items"])
        network_requests = sum(
            item["status"] in {"acquired", "unavailable"}
            and item["source_locator"] is not None
            for item in preparation["items"]
        )
        return self._complete(call, reason="experiment_resources_prepared",
            outputs={"preparation_sha256": reference["sha256"],
                     "ready_for_coding": preparation["status"] == "ready_for_coding",
                     "pending_count": pending},
            artifacts=[str(reference["sha256"])],
            outcome="positive" if preparation["status"] == "ready_for_coding" else "inconclusive",
            usage={"cost_microusd": 0, "executor_calls": 1,
                   "model_calls": 0, "network_requests": network_requests})


class ProposalPackageProjectSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, *, joint_review=False) -> None:
        super().__init__(workspace)
        self.joint_review = joint_review
        self._spec = build_skill_spec(
            skill_id="skill.proposal.package-project",
            skill_version="v2" if joint_review else "v1",
            capability_id=PACKAGE_PROJECT_CAPABILITY,
            input_schema={"anchor_sha256": "sha256", "candidate_sha256": "sha256", "design_ledger_sha256": "sha256", "evidence_view_sha256": "sha256", "execution_card_sha256": "sha256", "experiment_plan_sha256": "sha256", "method_sha256": "sha256", **({} if joint_review else {"hypothesis_review_sha256": "sha256", "hypothesis_set_sha256": "sha256"})},
            output_schema={"proposal_package_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        if self.joint_review:
            from .exploration_design import project_joint_package
            return project_joint_package(self, call)
        inputs = call["inputs"]
        anchor = validate_problem_anchor(self.workspace.read_json(str(inputs["anchor_sha256"])))
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(inputs["candidate_sha256"])))
        method = validate_method_design(self.workspace.read_json(str(inputs["method_sha256"])))
        experiment = validate_experiment_plan(self.workspace.read_json(str(inputs["experiment_plan_sha256"])))
        card = validate_execution_card(self.workspace.read_json(str(inputs["execution_card_sha256"])))
        view = validate_proposal_evidence_view(
            self.workspace.read_json(str(inputs["evidence_view_sha256"]))
        )
        hypothesis_set = validate_hypothesis_set(
            self.workspace.read_json(str(inputs["hypothesis_set_sha256"]))
        )
        review = validate_hypothesis_review(
            self.workspace.read_json(str(inputs["hypothesis_review_sha256"]))
        )
        ledger = validate_proposal_issue_ledger(
            self.workspace.read_json(str(inputs["design_ledger_sha256"]))
        )
        _validate_bound_reviewer_receipt(
            self.workspace,
            review["reviewer_receipt_sha256"],
            review["reviewer_identity"],
        )
        _validate_bound_reviewer_receipt(
            self.workspace,
            ledger["reviewer_receipt_sha256"],
            ledger["reviewer_identity"],
        )
        _validate_design_chain(
            candidate=candidate,
            method=method,
            experiment=experiment,
            evidence_view=view,
        )
        if anchor["evidence_view_sha256"] != _digest(view):
            raise ArtifactValidationError("Proposal package anchor evidence is cross-bound.")
        if (
            hypothesis_set["selected_candidate_id"] != candidate["candidate_id"]
            or candidate["status"] != "selected"
            or review["verdict"] != "accepted"
            or review["candidate_sha256"] != _digest(candidate)
            or review["evidence_view_sha256"] != _digest(view)
        ):
            raise ArtifactValidationError(
                "Proposal package requires an accepted selected hypothesis."
            )
        if (
            ledger["candidate_sha256"] != _digest(candidate)
            or ledger["proposer_identity"] != review["proposer_identity"]
            or ledger["reviewer_identity"] != review["reviewer_identity"]
            or ledger["issues"]
            or ledger["review_sha256"]
            != _design_review_binding(
                proposer_identity=ledger["proposer_identity"],
                reviewer_identity=ledger["reviewer_identity"],
                reviewer_receipt_sha256=str(ledger["reviewer_receipt_sha256"]),
                issues=ledger["issues"],
                candidate=candidate,
                method=method,
                experiment=experiment,
                evidence_view=view,
            )
        ):
            raise ArtifactValidationError(
                "Proposal package requires a clean independently reviewed design."
            )
        if (
            card["candidate_sha256"] != _digest(candidate)
            or card["method_sha256"] != _digest(method)
            or card["experiment_plan_sha256"] != _digest(experiment)
            or card["evidence_view_sha256"] != _digest(view)
        ):
            raise ArtifactValidationError("Proposal package execution card is cross-bound.")
        decision = card["decision_rules"]["supports"] if "decision_rules" in card else card["decision_rule"]
        projection = "\n".join((f"Question: {anchor['research_question']}", f"Hypothesis: {candidate['mechanism']}", f"Method: {method['mechanism']}", f"Diagnostic: {experiment['claim']}", f"Decision: {decision}"))
        package = build_agent_proposal_package(anchor_sha256=_digest(anchor), evidence_view_sha256=_digest(view), candidate_sha256=_digest(candidate), hypothesis_review_sha256=_digest(review), method_sha256=_digest(method), experiment_plan_sha256=_digest(experiment), diagnostic_card_sha256=_digest(card), design_ledger_sha256=_digest(ledger), projection=projection)
        reference = self.workspace.write_json(package)
        return self._complete(call, reason="agent_proposal_package_projected", outputs={"proposal_package_sha256": reference["sha256"]}, artifacts=[str(reference["sha256"])], outcome="positive")


@dataclass(frozen=True)
class ProposalDesignCapabilityPack:
    workspace: ResearchWorkspace
    proposer: ProposalProposerPort
    reviewer: ProposalReviewerPort
    joint_review: bool = False
    grouped: bool = False
    separated: bool = False
    subject_api_catalog: tuple[Mapping[str, object], ...] = ()

    def skills(self) -> tuple[SkillPort, ...]:
        _independent_identities(self.proposer.identity, self.reviewer.identity)
        return (
            ProblemAnchorSkill(self.workspace),
            HypothesisComposeSkill(self.workspace, self.proposer),
            HypothesisComposeSkill(self.workspace, self.proposer, rival=True),
            HypothesisReviseSkill(self.workspace, self.proposer),
            HypothesisSelectSkill(self.workspace),
            HypothesisReviewSkill(self.workspace, self.reviewer, self.proposer.identity),
            MethodDesignSkill(self.workspace, self.proposer, joint_review=self.joint_review),
            MinimumExperimentDesignSkill(
                self.workspace,
                self.proposer,
                joint_review=self.joint_review,
                grouped=self.grouped,
                separated=self.separated,
                subject_api_catalog=self.subject_api_catalog,
            ),
            ProposalDesignReviewSkill(
                self.workspace, self.reviewer, self.proposer.identity
            ),
            ProposalDesignReviseSkill(self.workspace, self.proposer, joint_review=self.joint_review),
            ProposalAdjudicateSkill(
                self.workspace, self.reviewer, self.proposer.identity
            ),
            ExecutionCardCompileSkill(self.workspace),
            ProposalPackageProjectSkill(self.workspace, joint_review=self.joint_review),
        )


@dataclass(frozen=True)
class ExperimentResourceCapabilityPack:
    workspace: ResearchWorkspace
    resource_root: Path
    local_catalog: Mapping[str, Path] | None = None
    fetcher: object | None = None
    max_asset_bytes: int = 4 * 1024 * 1024 * 1024
    environment: Mapping[str, object] | None = None
    supplied_resources: object | None = None

    def skills(self) -> tuple[SkillPort, ...]:
        return (ExperimentResourcePrepareSkill(
            self.workspace, resource_root=self.resource_root,
            local_catalog=self.local_catalog, fetcher=self.fetcher,
            max_asset_bytes=self.max_asset_bytes, environment=self.environment,
            supplied_resources=self.supplied_resources,
        ),)


def extend_registry_with_proposal(
    registry: SkillRegistry,
    *,
    workspace: ResearchWorkspace,
    proposer: ProposalProposerPort,
    reviewer: ProposalReviewerPort,
) -> SkillRegistry:
    return registry.extend(
        ProposalDesignCapabilityPack(workspace, proposer, reviewer).skills()
    )


def extend_registry_with_experiment_resources(
    registry: SkillRegistry, *, workspace: ResearchWorkspace, resource_root: Path,
    local_catalog: Mapping[str, Path] | None = None, fetcher=None,
    max_asset_bytes: int = 4 * 1024 * 1024 * 1024, environment=None,
    supplied_resources=None,
) -> SkillRegistry:
    return registry.extend(ExperimentResourceCapabilityPack(
        workspace, resource_root, local_catalog, fetcher, max_asset_bytes,
        environment, supplied_resources
    ).skills())


def proposal_skill_model_role_binding(
    skill: SkillPort,
) -> Mapping[str, object] | None:
    """Return a checked binding only for a registered Proposal Skill."""

    if not isinstance(skill, _ProposalSkill):
        raise ArtifactValidationError(
            "Registered Proposal capability is not implemented by a Proposal Skill."
        )
    return skill.model_role_binding

EVIDENCE_BIND_CAPABILITY = "proposal.evidence.bind"

PROPOSAL_CAPABILITIES = (
    PROBLEM_ANCHOR_CAPABILITY,
    HYPOTHESIS_COMPOSE_CAPABILITY,
    HYPOTHESIS_RIVAL_CAPABILITY,
    HYPOTHESIS_REVISE_CAPABILITY,
    HYPOTHESIS_SELECT_CAPABILITY,
    HYPOTHESIS_REVIEW_CAPABILITY,
    METHOD_DESIGN_CAPABILITY,
    EXPERIMENT_DESIGN_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY,
    DESIGN_REVISE_CAPABILITY,
    PROPOSAL_ADJUDICATE_CAPABILITY,
    EXECUTION_CARD_CAPABILITY,
    PACKAGE_PROJECT_CAPABILITY,
)

EXPERIMENT_RESOURCE_CAPABILITIES = (RESOURCE_PREPARE_CAPABILITY,)

PROPOSAL_EXECUTION_MODES = {
    PROBLEM_ANCHOR_CAPABILITY: "kernel_auto",
    HYPOTHESIS_COMPOSE_CAPABILITY: "policy_choice",
    HYPOTHESIS_RIVAL_CAPABILITY: "policy_choice",
    HYPOTHESIS_REVISE_CAPABILITY: "policy_choice",
    HYPOTHESIS_REVIEW_CAPABILITY: "reviewer_gate",
    HYPOTHESIS_SELECT_CAPABILITY: "policy_choice",
    METHOD_DESIGN_CAPABILITY: "policy_choice",
    EXPERIMENT_DESIGN_CAPABILITY: "policy_choice",
    DESIGN_REVIEW_CAPABILITY: "reviewer_gate",
    DESIGN_REVISE_CAPABILITY: "policy_choice",
    PROPOSAL_ADJUDICATE_CAPABILITY: "kernel_auto",
    EXECUTION_CARD_CAPABILITY: "kernel_auto",
    PACKAGE_PROJECT_CAPABILITY: "kernel_auto",
    RESOURCE_PREPARE_CAPABILITY: "policy_choice",
}
