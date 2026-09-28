from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Mapping
from edara.agent.contracts import ACTION_ATTEMPT_SCHEMA, EVIDENCE_SCHEMA, canonical_json_bytes, validate_action_attempt, validate_evidence
from edara.agent.proposal_contracts import build_complete_experiment_plan, build_hypothesis_candidate, build_hypothesis_review, build_hypothesis_set, build_method_design, build_minimum_experiment_plan, build_problem_anchor, build_proposal_evidence_view
from edara.agent.proposal_skills import ProposalDesignCapabilityPack
from edara.agent.research_contracts import build_research_model_call
from edara.agent.research_evidence_contracts import build_evidence_coverage, build_evidence_graph, build_evidence_prefix_verdict, build_evidence_relation, build_evidence_statement, build_research_artifact_collection
from edara.agent.skill import SkillRegistry
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import ObjectRef, StateRef

CREATED_AT = "2026-09-04T00:00:00Z"


SOURCE_SNAPSHOT = "a" * 64


PROPOSER_IDENTITY = {
    "adapter_id": "fixture-proposer-adapter",
    "model_id": "fixture-proposer-model",
    "provider_endpoint_id": "fixture-proposer-endpoint",
}


REVIEWER_IDENTITY = {
    "adapter_id": "fixture-reviewer-adapter",
    "model_id": "fixture-reviewer-model",
    "provider_endpoint_id": "fixture-reviewer-endpoint",
}


USAGE = {
    "cost_microusd": 0,
    "executor_calls": 1,
    "model_calls": 1,
    "network_requests": 0,
}


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _model_receipt(
    identity: Mapping[str, object], *, role: str, label: str, cost_microusd: int = 0
) -> dict[str, object]:
    return build_research_model_call(
        role=role,
        endpoint_id=identity["provider_endpoint_id"],
        configured_model=identity["model_id"],
        response_model=identity["model_id"],
        request_sha256=hashlib.sha256(f"request:{label}".encode()).hexdigest(),
        response_sha256=hashlib.sha256(f"response:{label}".encode()).hexdigest(),
        input_tokens=1,
        output_tokens=1,
        cost_microusd=cost_microusd,
        pricing_source="offline_fixture",
        status="completed",
    )


class MemoryWorkspace:
    def __init__(self, store: object | None = None) -> None:
        self.values: dict[str, dict[str, object]] = {}
        self.store = store

    def write_json(self, value: Mapping[str, object]) -> dict[str, object]:
        copied = json.loads(canonical_json_bytes(value).decode("utf-8"))
        digest = _digest(copied)
        self.values[digest] = copied
        return {
            "path": f"control/agent/v1/runtime-artifacts/{digest}.json",
            "sha256": digest,
            "size_bytes": len(canonical_json_bytes(copied)),
        }

    def read_json(self, digest: str) -> dict[str, object]:
        return deepcopy(self.values[digest])


class FakeProposer:
    identity = PROPOSER_IDENTITY

    def __init__(self) -> None:
        self.linked_payload = None
        self.hypothesis_extra: dict[str, object] = {}
        self.method_extra: dict[str, object] = {}
        self.experiment_extra: dict[str, object] = {}
        self.receipt_identity = dict(self.identity)
        self.receipt_role = "research_proposer"
        self.emit_receipt = True
        self.receipt_override: Mapping[str, object] | None = None
        self.usage = dict(USAGE)

    def _receipt(self, label: str):
        if not self.emit_receipt:
            return None
        if self.receipt_override is not None:
            return deepcopy(self.receipt_override)
        return _model_receipt(
            self.receipt_identity, role=self.receipt_role, label=label
        )

    def compose_hypothesis(self, **kwargs):
        rival = kwargs.get("parent") is not None
        payload = {
            "mechanism": (
                "An adaptive reset prevents repeated trajectory divergence."
                if rival
                else "A bounded correction reduces accumulated error."
            ),
            "intervention": (
                "Reset the trajectory after every third detected divergence."
                if rival
                else "Apply one correction at every second step."
            ),
            "observable_prediction": (
                "Repeated divergence events decrease against equal compute."
                if rival
                else "Validation error decreases against baseline."
            ),
            "falsification_rule": "Reject when the paired change is non-positive.",
            "rival_explanation": (
                "The change may follow from correction rather than reset."
                if rival
                else "The change may follow from added compute alone."
            ),
            "scope": "Development data under the fixed compute budget.",
            "assumptions": ["The evaluator is deterministic."],
            "unknowns": ["The useful correction interval is unknown."],
        }
        payload.update(self.hypothesis_extra)
        return (
            payload,
            self._receipt("compose_hypothesis"),
            deepcopy(self.usage),
        )

    def design_method(self, **_kwargs):
        payload = {
            "mechanism": "Apply a fixed residual correction.",
            "inputs": ["noisy state"],
            "outputs": ["corrected state"],
            "intervention_location": "Every second inference step.",
            "baseline_difference": "One fixed correction is the only difference.",
            "formalism": "x_next = base(x) + alpha * residual(x)",
            "excluded_complexity": ["No training-time update."],
        }
        payload.update(self.method_extra)
        return (
            payload,
            self._receipt("design_method"),
            deepcopy(self.usage),
        )

    def design_experiment(self, **_kwargs):
        payload = _complete_experiment_payload()
        payload.update(self.experiment_extra)
        return (
            payload,
            self._receipt("design_experiment"),
            deepcopy(self.usage),
        )

    def revise_linked(self, *, candidate, method, issues, **_kwargs):
        from edara.agent.proposal_skills import _METHOD_MODEL_FIELDS
        payload = self.linked_payload
        if payload is None:
            revised_method = {key: deepcopy(method[key]) for key in _METHOD_MODEL_FIELDS}
            revised_method["formalism"] += "; initialize x from the frozen input before each run."
            payload = dict(hypothesis=None, method=revised_method, experiment=None,
                responses=[dict(issue_id=item["issue_id"], response="Initialize the declared method explicitly.")
                           for item in issues],
                reason="Resolve the independent review with an explicit initialization rule.")
        return deepcopy(payload), self._receipt("revise_linked"), deepcopy(self.usage)


class FakeReviewer:
    identity = REVIEWER_IDENTITY

    def __init__(self) -> None:
        self.design_findings: list[dict[str, object]] = []
        self.design_calls = 0
        self.receipt_identity = dict(self.identity)
        self.receipt_role = "research_reviewer"
        self.emit_receipt = True
        self.receipt_override: Mapping[str, object] | None = None
        self.usage = dict(USAGE)

    def _receipt(self, label: str):
        if not self.emit_receipt:
            return None
        if self.receipt_override is not None:
            return deepcopy(self.receipt_override)
        return _model_receipt(
            self.receipt_identity, role=self.receipt_role, label=label
        )

    def review_design(self, **_kwargs):
        self.design_calls += 1
        return (
            deepcopy(self.design_findings),
            self._receipt("review_design"),
            deepcopy(self.usage),
        )

def _experiment_payload() -> dict[str, object]:
    """Frozen v1 payload used by the T1 migration semantic fixture."""
    return {
        "claim": "The correction lowers validation error under equal compute.",
        "assets": ["fixed fixture dataset"],
        "development_split": "validation split",
        "baselines": ["base condition"],
        "ablations": ["zero correction"],
        "comparators": ["equal-compute base"],
        "independent_variables": ["correction enabled"],
        "dependent_variables": ["mean validation error"],
        "control_variables": ["seed", "compute budget"],
        "metrics": ["mean absolute error"],
        "seeds": [11, 17, 23],
        "repetitions": 3,
        "resource_budget": "At most three CPU minutes.",
        "success_rule": "Accept direction when paired mean error is lower.",
        "failure_interpretation": "A non-positive change rejects the hypothesis.",
        "stop_conditions": ["Stop after all fixed seeds complete."],
    }


def _complete_experiment_payload() -> dict[str, object]:
    return {
        "analysis_plan": {
            "schema_version": "edara.api-analysis-plan/v1",
            "question": "Does correction lower development error under equal compute?",
            "unit_of_analysis": "Paired development observations within each seed.",
            "metrics": "Mean absolute prediction error by condition and seed.",
            "comparisons": "Average baseline minus correction error over the declared seeds.",
            "uncertainty": "Report each seed difference; no population inference from three seeds.",
            "missing_data_rule": "Any missing paired observation makes the comparison unavailable.",
            "critical_quantities": [{"key": "paired_error_reduction",
                "definition": "Mean baseline minus correction absolute error.", "unit": "error",
                "absolute_tolerance": 1e-12, "relative_tolerance": 1e-12}],
            "external_validation_cases": [{"name": "two-seed fixed contrast",
                "observations": [{"model_content": "{\"baseline\": 0.8, \"correction\": 0.4}"},
                                  {"model_content": "{\"baseline\": 0.6, \"correction\": 0.2}"}],
                "expected": {"schema_version": "edara.api-analysis-result/v1",
                    "quantities": [{"key": "paired_error_reduction", "value": 0.4,
                        "unit": "error", "n": 2, "missing_reason": None}], "limitations": []}}],
        },
        "experiment_kind": "exploratory",
        "research_question": "Does a fixed residual correction reduce development-set error under equal compute?",
        "non_goals": ["Do not estimate final-test performance."],
        "claim": "The correction lowers validation error under equal compute.",
        "assets": [
            {"asset_id": "fixture-dataset", "role": "dataset", "origin": "local",
             "identity": "fixed fixture dataset", "version": "v1", "locator": None,
             "expected_sha256": None, "required": True},
            {"asset_id": "metrics-output", "role": "input", "origin": "generated",
             "identity": "metrics generated by the experiment", "version": None,
             "locator": None, "expected_sha256": None, "required": True},
        ],
        "development_split": "validation split",
        "baselines": ["base condition"],
        "ablations": ["zero correction"],
        "comparators": ["equal-compute base"],
        "independent_variables": ["correction enabled"],
        "dependent_variables": ["mean validation error"],
        "control_variables": ["seed", "compute budget"],
        "metrics": ["mean absolute error"],
        "procedures": [
            {"step_id": "prepare-data", "operation": "prepare_data",
             "inputs": ["fixture-dataset"],
             "procedure": "Load the frozen development records and preserve their declared split without reshuffling.",
             "parameters": [], "outputs": ["prepared development records"], "depends_on": []},
            {"step_id": "run-conditions", "operation": "run_conditions",
             "inputs": ["prepared development records"],
             "procedure": "Run the base, zero-correction, and fixed-correction conditions for every declared seed with equal inference steps.",
             "parameters": [{"name": "correction_interval", "value": "2 inference steps"}],
             "outputs": ["per-condition predictions"], "depends_on": ["prepare-data"]},
            {"step_id": "measure", "operation": "measure",
             "inputs": ["per-condition predictions"],
             "procedure": "Compute mean absolute error per seed and report paired differences against the equal-compute base.",
             "parameters": [], "outputs": ["metrics.json", "decision.json"],
             "depends_on": ["run-conditions"]},
        ],
        "measurements": [
            {"metric": "mean absolute error",
             "definition": "Arithmetic mean of absolute prediction error over all development examples for each seed.",
             "inputs": ["per-condition predictions"],
             "aggregation": "Report each seed and the mean paired difference across seeds.",
             "interpretation": "Lower values favor the correction when compute and split are unchanged."}
        ],
        "seeds": [11, 17, 23],
        "repetitions": 3,
        "resource_requirements": [
            {"resource_type": "cpu", "amount": "1 logical core", "basis": "The fixture uses deterministic scalar operations.", "status": "verified"},
            {"resource_type": "duration", "amount": "At most three minutes", "basis": "Bounded synthetic development data.", "status": "estimated"},
        ],
        "success_rule": "Accept direction when paired mean error is lower.",
        "failure_interpretation": "A non-positive change rejects the hypothesis.",
        "inconclusive_interpretation": "Mixed seed directions or incomplete outputs do not distinguish the hypothesis.",
        "stop_conditions": ["Stop after all fixed seeds complete."],
        "expected_artifacts": [
            {"artifact_id": "metrics", "produced_by": "measure", "contents": "Per-seed and aggregate metrics."},
            {"artifact_id": "decision", "produced_by": "measure", "contents": "Support, failure, or inconclusive interpretation."},
        ],
    }


def _execute(skill, inputs: Mapping[str, object], *, source: str = SOURCE_SNAPSHOT):
    if skill.skill_spec['capability_id'] == 'proposal.design.review':
        inputs = {'research_review_sha256': '0' * 64, **inputs}
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=StateRef("proposal-fixture", 1, source).as_dict(),
        plan_node_id="proposal-test-node",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs=inputs,
        created_at=CREATED_AT,
    )
    return skill.execute(invocation)


def _object_ref(kind: str, value: Mapping[str, object]) -> dict[str, object]:
    serialized = canonical_json_bytes(value)
    digest = hashlib.sha256(serialized).hexdigest()
    return {
        "path": f"control/agent/v1/objects/{kind}/{digest}.json",
        "sha256": digest,
        "size_bytes": len(serialized),
    }


def _w11_source_bundle(
    workspace: MemoryWorkspace, *, source_snapshot_sha256: str
) -> dict[str, object]:
    quote = "A bounded correction reduces accumulated error."
    statement = build_evidence_statement(
        candidate_id="paper-fixture",
        parsed_paper_sha256="4" * 64,
        chunk_id="chunk-fixture",
        document_text_sha256="5" * 64,
        statement=quote,
        qualifiers=["fixed compute"],
        exact_quote=quote,
        quote_sha256=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
        char_start=0,
        char_end=len(quote),
    )
    statement_ref = workspace.write_json(statement)
    relation_receipt = _model_receipt(
        REVIEWER_IDENTITY,
        role="research_reviewer",
        label=f"w11-relation:{source_snapshot_sha256}",
    )
    relation_receipt_ref = workspace.write_json(relation_receipt)
    relation = build_evidence_relation(
        target_atom_id="atom-fixture",
        statement_sha256=statement_ref["sha256"],
        requested_need="direct_validation",
        relation="supports",
        status="accepted",
        quote_location_accurate=True,
        proposition_supported=True,
        condition_mechanism_sufficient=True,
        cross_sentence_complete=True,
        reason_code="relation_verified",
        reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256=relation_receipt_ref["sha256"],
    )
    relation_ref = workspace.write_json(relation)
    collection = build_research_artifact_collection(
        collection_kind="evidence_relations",
        source_sha256="6" * 64,
        items=[relation_ref["sha256"]],
    )
    collection_ref = workspace.write_json(collection)
    graph = build_evidence_graph(
        focus_portfolio_sha256="7" * 64,
        statement_sha256=[statement_ref["sha256"]],
        accepted_relation_sha256=[relation_ref["sha256"]],
        insufficient_relation_sha256=[],
    )
    graph_ref = workspace.write_json(graph)
    coverage = build_evidence_coverage(
        graph_sha256=graph_ref["sha256"],
        items=[
            {
                "atom_id": "atom-fixture",
                "required_relations": ["direct_validation"],
                "accepted_relations": ["supports"],
                "complete": True,
            }
        ],
        open_gap_sha256=[],
    )
    coverage_ref = workspace.write_json(coverage)
    prefix = build_evidence_prefix_verdict(
        graph_sha256=graph_ref["sha256"],
        coverage_sha256=coverage_ref["sha256"],
        reviewer_independent=True,
        status="accepted",
        reason_code="evidence_prefix_verified",
    )
    prefix_ref = workspace.write_json(prefix)
    source_snapshot_ref = {
        "path": "control/agent/v1/snapshots/00000000000000000001.json",
        "sha256": source_snapshot_sha256,
        "size_bytes": 1,
    }
    attempt = validate_action_attempt(
        {
            "schema_version": ACTION_ATTEMPT_SCHEMA,
            "attempt_id": "attempt-relation-review",
            "plan_node_id": "node-relation-review",
            "attempt_index": 1,
            "created_at": CREATED_AT,
            "source_snapshot": source_snapshot_ref,
            "origin": "native",
            "action_type": "evidence.relation.review",
            "result": {
                "state": "completed",
                "outcome": "positive",
                "failure_class": None,
                "reason_code": "evidence_relations_independently_reviewed",
            },
            "input_artifacts": [],
            "output_artifacts": [collection_ref],
            "cost": {
                "status": "not_applicable",
                "currency": None,
                "cost_microusd": None,
                "input_tokens": None,
                "output_tokens": None,
            },
            "verifier": {"status": "verified", "artifact": collection_ref},
            "source_receipt": None,
        }
    )
    attempt_ref = _object_ref("action_attempt", attempt)
    evidence = validate_evidence(
        {
            "schema_version": EVIDENCE_SCHEMA,
            "evidence_id": "evidence-fixture",
            "revision": 1,
            "created_at": CREATED_AT,
            "kind": "source",
            "artifact": relation_ref,
            "status": "active",
            "integrity_status": "verified",
            "scientific_validity": "established",
            "previous_revision": None,
            "derived_from": [],
            "source_attempt": attempt_ref,
            "reason_code": None,
        }
    )
    evidence_ref = _object_ref("evidence", evidence)
    view = build_proposal_evidence_view(
        source_snapshot_sha256=source_snapshot_sha256,
        evidence_prefix_verdict=prefix,
        evidence_sources=[
            {"evidence": evidence, "relation": relation, "statement": statement}
        ],
    )
    return {
        "attempt": attempt,
        "attempt_ref": attempt_ref,
        "collection": collection,
        "collection_ref": collection_ref,
        "coverage": coverage,
        "coverage_ref": coverage_ref,
        "evidence": evidence,
        "evidence_ref": evidence_ref,
        "graph": graph,
        "graph_ref": graph_ref,
        "prefix": prefix,
        "prefix_ref": prefix_ref,
        "relation": relation,
        "relation_ref": relation_ref,
        "relation_receipt": relation_receipt,
        "relation_receipt_ref": relation_receipt_ref,
        "statement": statement,
        "statement_ref": statement_ref,
        "view": view,
    }


def _base_artifacts(workspace: MemoryWorkspace) -> dict[str, object]:
    view = _w11_source_bundle(
        workspace, source_snapshot_sha256=SOURCE_SNAPSHOT
    )["view"]
    anchor = build_problem_anchor(
        research_scope_sha256="d" * 64,
        evidence_view_sha256=_digest(view),
        research_question="Does bounded correction reduce accumulated error?",
        constraints=["Use a fixed compute budget."],
        non_goals=["Do not claim final scientific validity."],
        success_conditions=["Produce a falsifiable diagnostic."],
        uncertainties=["Useful correction interval."],
    )
    candidate = build_hypothesis_candidate(
        revision=1,
        parent_candidate_id=None,
        trigger_reason="minimum_initial_hypothesis",
        evidence_view_sha256=_digest(view),
        evidence_ids=["evidence-fixture"],
        mechanism="A bounded correction reduces accumulated error.",
        intervention="Apply one correction at every second step.",
        observable_prediction="Validation error decreases against baseline.",
        falsification_rule="Reject when the paired change is non-positive.",
        rival_explanation="The change may follow from added compute alone.",
        scope="Development data under the fixed compute budget.",
        assumptions=["The evaluator is deterministic."],
        unknowns=["The useful correction interval is unknown."],
        status="selected",
    )
    hypothesis_set = build_hypothesis_set(
        evidence_view_sha256=_digest(view),
        candidates=[candidate],
        selected_candidate_id=candidate["candidate_id"],
    )
    reviewer_receipt_ref = workspace.write_json(
        _model_receipt(
            REVIEWER_IDENTITY,
            role="research_reviewer",
            label="base-hypothesis-review",
        )
    )
    hypothesis_review = build_hypothesis_review(
        candidate_sha256=_digest(candidate),
        evidence_view_sha256=_digest(view),
        proposer_identity=PROPOSER_IDENTITY,
        reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256=reviewer_receipt_ref["sha256"],
        verdict="accepted",
        issues=[],
    )
    method = build_method_design(
        candidate_sha256=_digest(candidate),
        evidence_view_sha256=_digest(view),
        evidence_ids=["evidence-fixture"],
        mechanism="Apply a fixed residual correction.",
        inputs=["noisy state"],
        outputs=["corrected state"],
        intervention_location="Every second inference step.",
        baseline_difference="One fixed correction is the only difference.",
        formalism="x_next = base(x) + alpha * residual(x)",
        excluded_complexity=["No training-time update."],
    )
    experiment = build_minimum_experiment_plan(
        candidate_sha256=_digest(candidate),
        method_sha256=_digest(method),
        **_experiment_payload(),
    )
    values = {
        "view": view,
        "anchor": anchor,
        "candidate": candidate,
        "hypothesis_set": hypothesis_set,
        "hypothesis_review": hypothesis_review,
        "method": method,
        "experiment": experiment,
    }
    refs = {name: workspace.write_json(value)["sha256"] for name, value in values.items()}
    return {**values, **{f"{name}_sha": digest for name, digest in refs.items()}}


def _legacy_base_artifacts() -> dict[str, object]:
    """Read the immutable T1 semantic fixture without constructing a new v2 relation."""
    path = Path(__file__).parent / "fixtures" / "t1-proposal-semantics.json"
    return json.loads(path.read_text(encoding="utf-8"))["expected"]


def _complete_base_artifacts(workspace: MemoryWorkspace) -> dict[str, object]:
    """Current v2 handoff fixture without changing the frozen T1 fixture."""
    values = _base_artifacts(workspace)
    experiment = build_complete_experiment_plan(
        candidate_sha256=_digest(values["candidate"]),
        method_sha256=_digest(values["method"]),
        **_complete_experiment_payload(),
    )
    experiment_sha = workspace.write_json(experiment)["sha256"]
    return {**values, "experiment": experiment, "experiment_sha": experiment_sha}


def _joint_base_artifacts(workspace: MemoryWorkspace) -> dict[str, object]:
    from edara.agent.proposal_contracts import validate_proposal_evidence_view
    values = _complete_base_artifacts(workspace)
    old_view = values["view"]
    evidence = []
    for item in old_view["evidence"]:
        refs = {
            name: ObjectRef("proposal-fixture", kind, schema, item[digest], 1).as_dict()
            for name, kind, schema, digest in (
                ("evidence_ref", "evidence", "edara.agent-evidence/v2", "evidence_sha256"),
                ("artifact_ref", "research_artifact", "edara.evidence-relation/v2", "artifact_sha256"),
                ("statement_ref", "research_artifact", "edara.evidence-statement/v1", "statement_sha256"),
            )
        }
        evidence.append(dict(item, **refs))
    body = dict(schema_version="edara.proposal-evidence-view/v4",
        source_state_ref=StateRef("proposal-fixture", 1, SOURCE_SNAPSHOT).as_dict(),
        completion_ref=ObjectRef("proposal-fixture", "completion", "edara.agent-completion/v2", "c" * 64, 1).as_dict(),
        evidence_prefix_verdict_sha256=old_view["evidence_prefix_verdict_sha256"],
        evidence_status="established", evidence=evidence, open_questions=[], limitations=[])
    values["view"] = validate_proposal_evidence_view(
        dict(body, evidence_view_id="proposal-evidence-" + _digest(body)))
    view_sha = _digest(values["view"])
    for name, builder, id_field in (
        ("candidate", build_hypothesis_candidate, "candidate_id"),
        ("anchor", build_problem_anchor, "anchor_id"),
    ):
        body = {key: value for key, value in values[name].items() if key not in {"schema_version", id_field}}
        body["evidence_view_sha256"] = view_sha
        values[name] = builder(**body)
    body = {key: value for key, value in values["method"].items() if key not in {"schema_version", "method_id"}}
    body.update(candidate_sha256=_digest(values["candidate"]), evidence_view_sha256=view_sha)
    values["method"] = build_method_design(**body)
    values["experiment"] = build_complete_experiment_plan(
        candidate_sha256=_digest(values["candidate"]), method_sha256=_digest(values["method"]),
        **_complete_experiment_payload())
    values["hypothesis_set"] = build_hypothesis_set(evidence_view_sha256=view_sha,
        candidates=[values["candidate"]], selected_candidate_id=values["candidate"]["candidate_id"])
    for name in ("view", "candidate", "anchor", "method", "experiment", "hypothesis_set"):
        values[name + "_sha"] = workspace.write_json(values[name])["sha256"]
    return values


def _registry(workspace: MemoryWorkspace, proposer=None, reviewer=None) -> SkillRegistry:
    return SkillRegistry(
        ProposalDesignCapabilityPack(
            workspace,
            proposer or FakeProposer(),
            reviewer or FakeReviewer(),
        ).skills()
    )
