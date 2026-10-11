from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Mapping, Protocol, Sequence
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .skill_contracts import canonical_sha256
from .proposal_contracts import (
    ZERO_SHA256,
    build_experiment_plan,
    build_complete_experiment_plan,
    build_hypothesis_semantic_fingerprint,
    build_hypothesis_candidate,
    build_hypothesis_set,
    build_method_design,
    build_problem_anchor,
    build_proposal_design_review_binding,
    build_proposal_issue_from_finding,
    build_proposal_issue_ledger,
    compile_complete_execution_card,
    validate_experiment_plan,
    validate_hypothesis_candidate,
    validate_hypothesis_set,
    validate_method_design,
    validate_problem_anchor,
    validate_proposal_evidence_binding,
    validate_proposal_evidence_membership,
    validate_proposal_evidence_view,
    validate_proposal_issue_ledger,
    validate_proposal_role_identities,
)
from .research_contracts import validate_research_model_call, validate_research_scope
from .research_evidence_skills import ResearchWorkspace
from .skill import SkillPort, SkillRegistry
from .skill_contracts import build_skill_result, build_skill_spec, validate_skill_invocation

PROBLEM_ANCHOR_CAPABILITY = "proposal.problem.anchor"


HYPOTHESIS_COMPOSE_CAPABILITY = "proposal.hypothesis.compose"


HYPOTHESIS_RIVAL_CAPABILITY = "proposal.hypothesis.rival.expand"


HYPOTHESIS_SELECT_CAPABILITY = "proposal.hypothesis.select"


METHOD_DESIGN_CAPABILITY = "proposal.method.design"


EXPERIMENT_DESIGN_CAPABILITY = "proposal.experiment.design"
LEGACY_EXPERIMENT_DESIGN_CAPABILITY = "proposal.experiment.minimum.design"


DESIGN_REVIEW_CAPABILITY = "proposal.design.review"


DESIGN_REVISE_CAPABILITY = "proposal.design.revise"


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
        "analysis_plan",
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

_EXPERIMENT_MODEL_OPTIONAL_FIELDS = frozenset({'execution_target', 'subject_api', 'experiment_scope', 'scope_reason', 'upgrade_conditions'})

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
        subject_api_catalog: Sequence[Mapping[str, object]] = (),
        experiment_scope: str | None = None,
        scope_reason: str | None = None,
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...

    def revise_linked(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        experiment: Mapping[str, object],
        issues: Sequence[Mapping[str, object]],
        strategy: str,
    ) -> tuple[Mapping[str, object], Mapping[str, object] | None, Mapping[str, int]]: ...


class ProposalReviewerPort(Protocol):
    identity: Mapping[str, object]

    def review_design(
        self,
        *,
        candidate: Mapping[str, object],
        method: Mapping[str, object],
        experiment: Mapping[str, object],
        evidence_view: Mapping[str, object],
    ) -> tuple[Sequence[Mapping[str, object]], Mapping[str, object] | None, Mapping[str, int]]: ...

def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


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
        or (receipt["response_model"] != identity["model_id"]
            and not (callable(getattr(workspace, 'accepts_review_response', None))
                     and workspace.accepts_review_response(identity, receipt['response_model'])))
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
        allow_empty=True,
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
        expected_role = ('research_reviewer' if self._bound_model_role in {'reviewer', 'scientific_reviewer'}
                         else f"research_{self._bound_model_role}")
        receipt_model = self._model()
        if (validated['role'] == 'research_reviewer' and expected_role == 'research_proposer'
                and getattr(self, '_composite', None) in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'}):
            auxiliary = self._dependency_reviewer
            current = _model_identity(auxiliary.identity, 'Proposal dependency Reviewer identity')
            if current != self._dependency_reviewer_identity:
                raise ArtifactValidationError('Proposal dependency Reviewer identity drifted.')
            expected_role = 'research_reviewer'
            receipt_model = getattr(auxiliary, 'model', None)
        if (
            validated["role"] != expected_role
            or validated["endpoint_id"] != current["provider_endpoint_id"]
            or validated["configured_model"] != current["model_id"]
            or (validated["response_model"] != current["model_id"]
                and not (callable(getattr(receipt_model, 'accepts_response_model', None))
                         and receipt_model.accepts_response_model(validated['response_model'])))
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

    def _write_proposal_result(self, result):
        """Persist each real receipt; a composition is provenance, never a receipt."""
        from .proposal_composition import CompositeProposalResult, validate_composition
        if not isinstance(result, CompositeProposalResult):
            raise ArtifactValidationError("Composite Proposal port requires its structured result.")
        if not result.receipts or len(result.receipts) != len(result.usages):
            raise ArtifactValidationError("Composite Proposal receipts and usage differ.")
        refs = []
        total = dict(cost_microusd=0, executor_calls=1, model_calls=0, network_requests=0)
        for receipt, usage in zip(result.receipts, result.usages):
            validated = self._validated_model_receipt(receipt)
            # Native output reuse carries the real historical receipt and zero new usage.
            if usage == dict(cost_microusd=0, executor_calls=1, model_calls=0, network_requests=0):
                normalized = dict(usage)
            else:
                normalized = self._validated_model_usage(validated, usage)
            refs.append(str(self.workspace.write_json(validated)["sha256"]))
            for field in ("cost_microusd", "model_calls", "network_requests"):
                total[field] += normalized[field]
        composition = validate_composition(result.composition)
        if (composition['payload_sha256'] != _digest(result.payload)
                or [row['receipt_sha256'] for row in composition['attempts']] != refs):
            raise ArtifactValidationError("Proposal composition differs from its payload or ordered receipts.")
        refs.append(str(self.workspace.write_json(composition)["sha256"]))
        return result.payload, refs, total

    def _author_alignment(self, response, evidence_view):
        config = getattr(self._bound_model_port, 'rubrics', None)
        if config is None:
            return response, None
        from .proposal_rubrics import unpack_author
        from .output_feedback import ModelOutputError
        from .store_v2 import StateStoreError
        try:
            return unpack_author(response, evidence_ids=[r['evidence_id'] for r in evidence_view['evidence']])
        except StateStoreError as error:
            raise ModelOutputError(str(error)) from error

    def _write_author_alignment(self, *, stage, artifact, payload, rows, evidence_view, receipt):
        if rows is None:
            return []
        from .proposal_rubrics import bind_alignment, stage_view
        record = bind_alignment(stage=stage_view(self._bound_model_port.rubrics, stage),
            artifact=artifact, payload=payload, rows=rows, evidence_view=evidence_view, receipt=receipt)
        return [self.workspace.write_json(record)['sha256']]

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
                "Produce one evidence-bound falsifiable hypothesis with explicit open questions",
                "Compile one API experiment execution card with an offline analysis plan",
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
            skill_version=("v3" if getattr(proposer, 'explicit_rubric_paths', False) else "v2") if getattr(proposer, 'rubrics', None) is not None else "v1",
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
        payload, alignment = self._author_alignment(payload, view)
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
        artifacts += self._write_author_alignment(stage='hypothesis', artifact=candidate, payload=payload,
            rows=alignment, evidence_view=view, receipt=receipt)
        return self._complete(
            call,
            reason="hypothesis_candidate_composed",
            outputs={"candidate_sha256": candidate_ref["sha256"], "hypothesis_set_sha256": set_ref["sha256"], "candidate_count": len(candidates)},
            artifacts=artifacts,
            usage=usage,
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
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.method-design",
            skill_version=("v5" if getattr(proposer, 'typed_method_parameters', False) else
                "v4" if getattr(proposer, 'explicit_rubric_paths', False) else "v3") if getattr(proposer, 'rubrics', None) is not None else "v2",
            capability_id=METHOD_DESIGN_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "hypothesis_set_sha256": "sha256",
            },
            output_schema={"method_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write", "model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["budget_exhausted", "harness_failure", "plan_error", "resource_unavailable"],
            idempotency="content_hash",
            compensation_action=None,
        )
        if getattr(proposer, 'condition_aware_proposal', None) is not None:
            from .condition_aware_proposal import SKILL_VERSION
            self._spec = dict(self._spec, skill_version=SKILL_VERSION,
                input_schema=dict(self._spec['input_schema'], comparison_sha256='sha256'))
            self._spec = build_skill_spec(**{k: v for k, v in self._spec.items()
                                            if k not in {'schema_version', 'skill_spec_id'}})

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        candidate = validate_hypothesis_candidate(self.workspace.read_json(str(call["inputs"]["candidate_sha256"])))
        view = validate_proposal_evidence_view(self.workspace.read_json(str(call["inputs"]["evidence_view_sha256"])))
        hypothesis_set = validate_hypothesis_set(
            self.workspace.read_json(str(call["inputs"]["hypothesis_set_sha256"]))
        )
        from .preparation_revision import permits_linked_method
        linked=permits_linked_method(self.workspace,call)
        expected_view = ('edara.proposal-evidence-view/v5' if getattr(self.proposer, 'rubrics', None) is not None
                         else 'edara.proposal-evidence-view/v4')
        if (view["schema_version"] != expected_view
                or (not linked and (candidate["status"] != "selected"
                    or hypothesis_set["selected_candidate_id"] != candidate["candidate_id"]))
                or hypothesis_set["evidence_view_sha256"] != _digest(view)):
            raise ArtifactValidationError("Method draft requires the selected candidate and current Evidence view.")
        _validate_candidate_evidence(candidate, view)
        return self._design(call, candidate, view)

    def _design(self, call, candidate, view):
        extra = {}
        if getattr(self.proposer, 'condition_aware_proposal', None) is not None:
            from .proposal_conditions import validate_comparison
            comparison = validate_comparison(self.workspace.read_json(call['inputs']['comparison_sha256']))
            if (comparison['outcome'] != 'selected' or comparison['selected_candidate_id'] != candidate['parent_candidate_id']
                    or comparison['evidence_view_sha256'] != _digest(view)
                    or comparison['anchor_sha256'] != candidate['anchor_sha256']):
                raise ArtifactValidationError('Method must consume the independent comparison of its selected candidate.')
            extra['comparison'] = comparison
        payload, receipt, usage = self.proposer.design_method(candidate=candidate, evidence_view=view, **extra)
        from .method_document_recovery import artifact_schema
        from .proposal_contracts import METHOD_DOCUMENT_SCHEMA
        schema = artifact_schema(self.proposer, call)
        resources=getattr(getattr(self.proposer,'model',None),'preparation_resources',None)
        preparation=callable(resources) and resources() is not None
        if preparation:
            from .proposal_contracts import METHOD_PREPARATION_SCHEMA
            schema=METHOD_PREPARATION_SCHEMA
        if schema == METHOD_DOCUMENT_SCHEMA:
            if usage != dict(cost_microusd=0, model_calls=0, executor_calls=1, network_requests=0):
                raise ArtifactValidationError('Recovered Method document must reuse its saved final without a new call.')
            receipt_sha = str(self.workspace.write_json(self._validated_model_receipt(receipt))['sha256'])
        else:
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
        payload, alignment = self._author_alignment(payload, view)
        from .output_feedback import validate_generated
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_METHOD_MODEL_FIELDS | ({"preparation_requirements"} if preparation else set()),
                context="Method proposer output",
            ),
        )
        method = validate_generated(
            getattr(self.proposer, "model", None),
            build_method_design,
            schema_version=schema,
            candidate_sha256=_digest(candidate),
            evidence_view_sha256=_digest(view),
            evidence_ids=list(candidate["evidence_ids"]),
            **payload,
        )
        from .prepared_subject_data import effective, validate_method
        if self.workspace.store is not None and effective(self.workspace.store.view()) is not None:
            validate_generated(getattr(self.proposer, "model", None), lambda: validate_method(method))
        reference = self.workspace.write_json(method)
        artifacts = [str(reference["sha256"]), receipt_sha]
        artifacts += self._write_author_alignment(stage='method', artifact=method, payload=payload,
            rows=alignment, evidence_view=view, receipt=receipt)
        return self._complete(call, reason="minimum_method_designed", outputs={"method_sha256": reference["sha256"]}, artifacts=artifacts, usage=usage)


class MinimumExperimentDesignSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *,
                 subject_api_catalog=(), capability_id=EXPERIMENT_DESIGN_CAPABILITY, composite=False,
                 dependency_reviewer=None) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.subject_api_catalog = tuple(dict(item) for item in subject_api_catalog)
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        is_generic = capability_id == EXPERIMENT_DESIGN_CAPABILITY
        self._generic = is_generic
        self._composite = composite
        if composite in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'}:
            if dependency_reviewer is None:
                raise ArtifactValidationError('Reviewed dependencies require a bound independent Reviewer.')
            _independent_identities(self.proposer_identity, dependency_reviewer.identity)
            self._dependency_reviewer = dependency_reviewer
            self._dependency_reviewer_identity = dict(dependency_reviewer.identity)
            self.proposer.dependency_reviewer = dependency_reviewer
        self._spec = build_skill_spec(
            skill_id=("skill.proposal.experiment-design" if is_generic
                      else "skill.proposal.minimum-experiment"),
            skill_version="v17" if composite == "v11" else "v16" if composite == "v10" else "v15" if composite == "v9" else "v14" if composite == "v8" else "v13" if composite == "v7" else "v12" if composite == "v6" else "v11" if composite == "v5" else "v10" if composite == "v4" else "v9" if composite == "v3" else "v8" if composite == "v2" else "v7" if composite else "v6",
            capability_id=capability_id,
            input_schema=(
                {"candidate_sha256": "sha256", "evidence_view_sha256": "sha256",
                 "method_sha256": "sha256", "experiment_scope": "string",
                 "scope_reason": "string", "policy_view_sha256": "sha256",
                 "scope_state_ref_sha256": "sha256"}
                if is_generic else
                {"candidate_sha256": "sha256", "evidence_view_sha256": "sha256",
                 "method_sha256": "sha256"}
            ),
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
        selected_scope = selected_reason = policy_view_sha256 = scope_state_ref_sha256 = None
        source_state_ref = dict(call["source_state_ref"])
        if self._generic:
            selected_scope = str(call["inputs"]["experiment_scope"])
            selected_reason = str(call["inputs"]["scope_reason"])
            policy_view_sha256 = str(call["inputs"]["policy_view_sha256"])
            scope_state_ref_sha256 = str(call["inputs"]["scope_state_ref_sha256"])
            # The Policy decision may have been prepared before a recoverable
            # journal/recovery commit advanced the execution head.  The
            # explicit scope hash therefore binds the decision's source view,
            # while the invocation envelope binds the current execution view;
            # these are intentionally distinct StateRefs.
            if (re.fullmatch(r"[0-9a-f]{64}", scope_state_ref_sha256) is None
                    or re.fullmatch(r"[0-9a-f]{64}", policy_view_sha256) is None):
                raise ArtifactValidationError("Experiment scope binding hashes are invalid.")
            # During a native execution the unfinished turn is the durable
            # source of the Policy decision.  Check its StateRef hash here so
            # a tampered invocation cannot relabel the decision provenance.
            from .turn_state import pending_turn
            store = getattr(self.workspace, "store", None)
            view = getattr(store, "view", None)
            if callable(view):
                view = view()
            pending = pending_turn(view) if view is not None else None
            if pending is not None:
                selected = pending.get("selected_action", {})
                repair_or_revision = bool(
                    view is not None
                    and hasattr(view, "get")
                    and (
                        view.get("repair_requests", call["plan_node_id"]) is not None
                        or view.get("revision_selections", call["plan_node_id"]) is not None
                        or view.get("work_successor_selections", call["plan_node_id"]) is not None
                    )
                )
                if (not repair_or_revision
                        and selected.get("capability_id") == EXPERIMENT_DESIGN_CAPABILITY
                        and selected.get("plan_node_id") == call["plan_node_id"]
                        and canonical_sha256(pending["source_state_ref"]) != scope_state_ref_sha256):
                    raise ArtifactValidationError("Experiment scope StateRef differs from the selected Policy turn.")
        proposer_args = dict(candidate=candidate, method=method,
                             subject_api_catalog=self.subject_api_catalog)
        if self._composite == 'v11':
            proposer_args['evidence_view'] = self.workspace.read_json(call['inputs']['evidence_view_sha256'])
        if self._generic:
            proposer_args.update(experiment_scope=selected_scope, scope_reason=selected_reason)
        if self._composite in {'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9', 'v10', 'v11'} and view is not None:
            from .experiment_commitment import commitment_for_inputs
            commitment = commitment_for_inputs(view, call['inputs'])
            if commitment is not None:
                if commitment['materials'] != {key: call['inputs'][key] for key in ('candidate_sha256', 'method_sha256')}:
                    raise ArtifactValidationError('Experiment inputs differ from the Policy allocation materials.')
                proposer_args['experiment_commitment'] = commitment
            from .result_action_intent import experiment_followup
            followup = experiment_followup(view, call['inputs'])
            if followup is not None:
                proposer_args['result_followup'] = followup
        if self._composite:
            payload, model_refs, usage = self._write_proposal_result(
                self.proposer.design_experiment_parts(**proposer_args))
        else:
            payload, receipt, usage = self.proposer.design_experiment(**proposer_args)
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
            model_refs = [receipt_sha]
        from .output_feedback import validate_generated
        hook=getattr(getattr(self.proposer,'model',None),'preparation_resources',None)
        preparation=callable(hook) and hook() is not None
        payload = validate_generated(
            getattr(self.proposer, "model", None),
            lambda: _exact_model_payload(
                payload,
                fields=_EXPERIMENT_MODEL_REQUIRED_FIELDS | ({'preparation_requirements'} if preparation else set()),
                optional=_EXPERIMENT_MODEL_OPTIONAL_FIELDS,
                context="Experiment proposer output",
            ),
        )
        builder = build_complete_experiment_plan
        if self._generic:
            if "experiment_scope" in payload and payload["experiment_scope"] != selected_scope:
                raise ArtifactValidationError("Experiment plan scope differs from the Policy selection.")
            if "scope_reason" in payload and payload["scope_reason"] != selected_reason:
                raise ArtifactValidationError("Experiment plan scope reason differs from the Policy binding.")
            if selected_scope == "exploratory" and not payload.get("upgrade_conditions"):
                payload = dict(payload, upgrade_conditions=[
                    "Upgrade to a complete experiment when this exploratory result does not resolve the declared uncertainty."
                ])
            elif selected_scope == "complete" and "upgrade_conditions" not in payload:
                payload = dict(payload, upgrade_conditions=[])
            payload = dict(payload, experiment_scope=selected_scope, scope_reason=selected_reason,
                           source_state_ref=source_state_ref,
                           scope_state_ref_sha256=scope_state_ref_sha256,
                           policy_view_sha256=policy_view_sha256)
            builder = build_experiment_plan
        plan = validate_generated(
            getattr(self.proposer, "model", None), builder,
            candidate_sha256=_digest(candidate), method_sha256=_digest(method), **payload,
        )
        reference = self.workspace.write_json(plan)
        artifacts = [str(reference["sha256"]), *model_refs]
        return self._complete(call, reason="experiment_designed", outputs={"experiment_plan_sha256": reference["sha256"]}, artifacts=artifacts, usage=usage)


class ProposalDesignReviewSkill(_ProposalSkill):
    def __init__(
        self,
        workspace: ResearchWorkspace,
        reviewer: ProposalReviewerPort,
        proposer_identity: Mapping[str, object],
        *, execution_checks=False, batched=False,
    ) -> None:
        super().__init__(workspace)
        self.execution_checks = execution_checks or batched
        self.batched = batched
        if batched and getattr(reviewer, 'review_version', None) not in {'v3', 'v4', 'v5', 'v6'}:
            raise ArtifactValidationError('Batched scientific review requires its versioned model port.')
        self.reviewer = reviewer
        self.proposer_identity, self.reviewer_identity = _independent_identities(
            proposer_identity, reviewer.identity
        )
        if self._bind_model_port(reviewer, role="reviewer") != self.reviewer_identity:
            raise ArtifactValidationError("Proposal reviewer identity drifted.")
        self._spec = build_skill_spec(
            skill_id="skill.proposal.design-review",
            skill_version="v6" if batched and reviewer.review_version == "v6" else "v5" if batched and reviewer.review_version == "v5" else "v4" if batched and reviewer.review_version == "v4" else "v3" if batched else "v2" if execution_checks else "v1",
            capability_id=DESIGN_REVIEW_CAPABILITY,
            input_schema={
                "candidate_sha256": "sha256",
                "evidence_view_sha256": "sha256",
                "experiment_plan_sha256": "sha256",
                "method_sha256": "sha256",
                "research_review_sha256": "sha256",
            },
            output_schema={
                "accepted": "boolean",
                "issue_count": "integer",
                "ledger_sha256": "sha256",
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
        from .proposal_review_state import design_review_feedback
        feedback = design_review_feedback(self.workspace, call['inputs'],
            cycle_view=self.workspace.store.view() if self.execution_checks else None)
        preflight = None
        if self.execution_checks:
            from .prepared_subject_data import admit_card
            admit_card(self.workspace.store.view(), dict(experiment,
                experiment_plan_sha256=call['inputs']['experiment_plan_sha256']))
            from .experiment_commitment import commitment_for_inputs
            from .execution_preflight import execution_preflight, frozen_subject_config
            from .effective_budget import budget_arguments
            budget_view = self.workspace.store.view()
            saved_hook = getattr(self.reviewer.model, 'saved_review_inputs', None)
            saved_inputs = saved_hook() if callable(saved_hook) else None
            preflight = saved_inputs.get('execution_preflight') if saved_inputs is not None else execution_preflight(experiment,
                subject_config=frozen_subject_config(budget_view),
                experiment_commitment=commitment_for_inputs(budget_view, experiment),
                **budget_arguments(budget_view, experiment, at_state_ref=call['source_state_ref']))
        from .scientific_authority import enabled as feasibility_enabled
        if (preflight is not None and feasibility_enabled(self.workspace.store.view())
                and any(i.get('blocks') in {'design','collection'} for i in preflight.get('issues',[]))):
            from .preparation_planning import PreparationBlocked
            raise PreparationBlocked([dict(reason='execution_preflight_required',diagnostics=preflight['issues'])])
        reviewed = self.reviewer.review_design(candidate=candidate, method=method,
            experiment=experiment, evidence_view=view,
            **({'research_feedback': feedback} if feedback is not None else {}),
            **({'execution_preflight': preflight} if preflight is not None else {}),
            **({'experiment_commitment': commitment_for_inputs(self.workspace.store.view(), experiment)} if self.batched else {}))
        review_artifacts = []
        if self.batched:
            from .proposal_review_v3 import BatchedReviewResult, validate_dossier
            if not isinstance(reviewed, BatchedReviewResult):
                raise ArtifactValidationError('Batched review requires its complete sourced dossier.')
            dossier = validate_dossier(reviewed.dossier)
            usage = dict(cost_microusd=0, executor_calls=1, model_calls=0, network_requests=0)
            for receipt, call_usage in zip(reviewed.receipts, reviewed.usages):
                receipt_sha, normalized = self._write_model_receipt(receipt, call_usage)
                review_artifacts.append(receipt_sha)
                for field in ('cost_microusd', 'model_calls', 'network_requests'):
                    usage[field] += normalized[field]
            if (len(reviewed.receipts) != len(reviewed.usages) or not reviewed.receipts
                    or dossier['final_receipt_sha256'] != receipt_sha
                    or [row['receipt_sha256'] for row in dossier['attempts']] != review_artifacts):
                raise ArtifactValidationError('Batched review provenance differs from its actual model receipts.')
            review_artifacts.append(str(self.workspace.write_json(dossier)['sha256']))
            drafts = reviewed.issues
        else:
            drafts, receipt, usage = reviewed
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
            builder, extra = build_proposal_issue_ledger, {}
            if self.batched and self.reviewer.review_version == 'v6':
                from .proposal_rubrics_review import build_ledger
                from .proposal_rubrics_native import final_assessment
                builder = build_ledger
                extra['assessment'] = final_assessment(dossier['frozen_inputs'], receipt_sha,
                                                       dossier['final_response']['ratings'])
            return builder(
                candidate_sha256=_digest(candidate),
                review_sha256=review_binding,
                proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity,
                reviewer_receipt_sha256=receipt_sha,
                issues=issues,
                **extra,
            )
        ledger = validate_generated(getattr(self.reviewer, "model", None), validate_review_output)
        issues = ledger["issues"]
        reference = self.workspace.write_json(ledger)
        artifacts = [str(reference["sha256"]), receipt_sha, *review_artifacts]
        return self._complete(
            call,
            reason="proposal_design_independently_reviewed",
            outputs={
                "accepted": not issues,
                "issue_count": len(issues),
                "ledger_sha256": reference["sha256"],
            },
            artifacts=artifacts,
            usage=usage,
            outcome="positive" if not issues else "inconclusive",
        )


class ProposalDesignReviseSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace, proposer: ProposalProposerPort, *, composite=False,
                 dependency_reviewer=None) -> None:
        super().__init__(workspace)
        self.proposer = proposer
        self.proposer_identity = self._bind_model_port(proposer, role="proposer")
        self._composite = composite
        if composite in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'}:
            if dependency_reviewer is None:
                raise ArtifactValidationError('Reviewed dependencies require a bound independent Reviewer.')
            _independent_identities(self.proposer_identity, dependency_reviewer.identity)
            self._dependency_reviewer = dependency_reviewer
            self._dependency_reviewer_identity = dict(dependency_reviewer.identity)
            self.proposer.dependency_reviewer = dependency_reviewer
        self._spec = build_skill_spec(
            skill_id="skill.proposal.design-revise",
            skill_version="v13" if composite == "v11" else "v12" if composite == "v10" else "v11" if composite == "v9" else "v10" if composite == "v8" else "v9" if composite == "v7" else "v8" if composite == "v6" else "v7" if composite == "v5" else "v6" if composite == "v4" else "v5" if composite == "v3" else "v4" if composite == "v2" else "v3" if composite else "v2",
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
        strategies = {0: "narrow_hypothesis", 1: "revise_method", 2: "revise_experiment"}
        if strategy_code not in strategies:
            raise ArtifactValidationError("Proposal revision strategy is invalid.")
        strategy = strategies[strategy_code]
        from .exploration_design import revise_linked_design
        from .output_feedback import validate_generated
        issues = [item for item in ledger['issues'] if item['status'] == 'open']
        if not issues:
            raise ArtifactValidationError('Linked revision requires actual open issues.')
        arguments = dict(candidate=candidate, method=method, experiment=experiment,
                         issues=issues, strategy=strategy)
        if self._composite in {'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9', 'v10', 'v11'}:
            from .execution_preflight import frozen_subject_config
            from .subject_api import subject_api_ports
            setting = frozen_subject_config(self.workspace.store.view())
            arguments['subject_api_catalog'] = [dict(port=name, identity=s['identity'], limits=s['limits'])
                for name, s in subject_api_ports(setting)] if setting is not None else []
        if self._composite:
            if self._composite == 'v11':
                arguments['evidence_view'] = view
            payload, model_refs, usage = self._write_proposal_result(
                self.proposer.revise_linked_parts(**arguments))
        else:
            payload, receipt, usage = self.proposer.revise_linked(**arguments)
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
            model_refs = [receipt_sha]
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
            artifacts=[*refs, *model_refs], usage=usage)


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
        card = compile_complete_execution_card(
            candidate_sha256=_digest(candidate), method_sha256=_digest(method),
            evidence_view_sha256=_digest(view), experiment_plan=experiment)
        reference = self.workspace.write_json(card)
        return self._complete(call, reason="diagnostic_execution_card_compiled", outputs={"execution_card_sha256": reference["sha256"]}, artifacts=[str(reference["sha256"])])


class ProposalPackageProjectSkill(_ProposalSkill):
    def __init__(self, workspace: ResearchWorkspace) -> None:
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.proposal.package-project",
            skill_version="v2",
            capability_id=PACKAGE_PROJECT_CAPABILITY,
            input_schema={"anchor_sha256": "sha256", "candidate_sha256": "sha256", "design_ledger_sha256": "sha256", "evidence_view_sha256": "sha256", "execution_card_sha256": "sha256", "experiment_plan_sha256": "sha256", "method_sha256": "sha256"},
            output_schema={"proposal_package_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected", "harness_failure", "plan_error"],
            idempotency="content_hash",
            compensation_action=None,
        )

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = self._call(invocation)
        from .exploration_design import project_joint_package
        return project_joint_package(self, call)


@dataclass(frozen=True)
class ProposalDesignCapabilityPack:
    workspace: ResearchWorkspace
    proposer: ProposalProposerPort
    reviewer: ProposalReviewerPort
    subject_api_catalog: tuple[Mapping[str, object], ...] = ()
    composite: bool = False

    def skills(self) -> tuple[SkillPort, ...]:
        _independent_identities(self.proposer.identity, self.reviewer.identity)
        skills = (
            ProblemAnchorSkill(self.workspace),
            HypothesisComposeSkill(self.workspace, self.proposer),
            HypothesisComposeSkill(self.workspace, self.proposer, rival=True),
            HypothesisSelectSkill(self.workspace),
            MethodDesignSkill(self.workspace, self.proposer),
            MinimumExperimentDesignSkill(
                self.workspace, self.proposer, subject_api_catalog=self.subject_api_catalog,
                composite=self.composite, dependency_reviewer=self.reviewer if self.composite in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'} else None,
            ),
            MinimumExperimentDesignSkill(
                self.workspace, self.proposer, subject_api_catalog=self.subject_api_catalog,
                capability_id=LEGACY_EXPERIMENT_DESIGN_CAPABILITY,
            ),
            ProposalDesignReviewSkill(
                self.workspace, self.reviewer, self.proposer.identity,
                execution_checks=self.composite in {'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9', 'v10', 'v11'},
                batched=self.composite in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'},
            ),
            ProposalDesignReviseSkill(self.workspace, self.proposer, composite=self.composite,
                dependency_reviewer=self.reviewer if self.composite in {'v6', 'v7', 'v8', 'v9', 'v10', 'v11'} else None),
            ExecutionCardCompileSkill(self.workspace),
            ProposalPackageProjectSkill(self.workspace),
        )
        if getattr(self.proposer, 'condition_aware_proposal', None) is not None:
            from .proposal_condition_runtime import ConditionedAnchorSkill, ConditionedComposeSkill, ConditionedSelectSkill
            from .proposal_delivery_skills import ResearchProposalPlanSkill, ResearchProposalReviewSkill
            replacements = {
                PROBLEM_ANCHOR_CAPABILITY: ConditionedAnchorSkill(self.workspace, self.proposer),
                HYPOTHESIS_COMPOSE_CAPABILITY: ConditionedComposeSkill(self.workspace, self.proposer),
                HYPOTHESIS_SELECT_CAPABILITY: ConditionedSelectSkill(self.workspace, self.reviewer),
                EXPERIMENT_DESIGN_CAPABILITY: ResearchProposalPlanSkill(self.workspace, self.proposer),
                DESIGN_REVIEW_CAPABILITY: ResearchProposalReviewSkill(self.workspace, self.reviewer, self.proposer.identity),
            }
            # Candidate diversity belongs to the single two-candidate composition.
            skills = tuple(replacements.get(s.skill_spec['capability_id'], s) for s in skills
                           if s.skill_spec['capability_id'] != HYPOTHESIS_RIVAL_CAPABILITY)
        return skills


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
    HYPOTHESIS_SELECT_CAPABILITY,
    METHOD_DESIGN_CAPABILITY,
    EXPERIMENT_DESIGN_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY,
    DESIGN_REVISE_CAPABILITY,
    EXECUTION_CARD_CAPABILITY,
    PACKAGE_PROJECT_CAPABILITY,
)


PROPOSAL_EXECUTION_MODES = {
    PROBLEM_ANCHOR_CAPABILITY: "kernel_auto",
    HYPOTHESIS_COMPOSE_CAPABILITY: "policy_choice",
    HYPOTHESIS_RIVAL_CAPABILITY: "policy_choice",
    HYPOTHESIS_SELECT_CAPABILITY: "policy_choice",
    METHOD_DESIGN_CAPABILITY: "policy_choice",
    EXPERIMENT_DESIGN_CAPABILITY: "policy_choice",
    DESIGN_REVIEW_CAPABILITY: "reviewer_gate",
    DESIGN_REVISE_CAPABILITY: "policy_choice",
    EXECUTION_CARD_CAPABILITY: "kernel_auto",
    PACKAGE_PROJECT_CAPABILITY: "kernel_auto",
}
