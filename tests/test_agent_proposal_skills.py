from typing import Mapping

import pytest

from edara.agent.proposal_contracts import build_hypothesis_candidate, build_hypothesis_review, build_hypothesis_set, build_method_design, build_proposal_issue_ledger, compile_complete_execution_card, validate_agent_proposal_package, validate_hypothesis_review, validate_hypothesis_set, validate_proposal_adjudication, validate_proposal_issue_ledger, validate_proposal_review_budget

from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY, EXECUTION_CARD_CAPABILITY, HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_REVIEW_CAPABILITY, HYPOTHESIS_RIVAL_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY, METHOD_DESIGN_CAPABILITY, PACKAGE_PROJECT_CAPABILITY, PROPOSAL_ADJUDICATE_CAPABILITY, PROPOSAL_CAPABILITIES, PROPOSAL_EXECUTION_MODES, ProposalDesignCapabilityPack, extend_registry_with_proposal

from edara.agent.research_contracts import build_research_model_call

from edara.agent.skill import FakeSkillAdapter, SkillRegistry

from edara.agent.skill_contracts import canonical_sha256

from edara.agent.store_v2 import StateRef

from edara.agent.experiment_cycle import IMPLEMENTATION_REVIEW_SCHEMA, validate_implementation_review

from edara.errors import ArtifactValidationError

from proposal_fixture import FakeProposer, FakeReviewer, MemoryWorkspace, PROPOSER_IDENTITY, REVIEWER_IDENTITY, SOURCE_SNAPSHOT, _base_artifacts, _complete_base_artifacts, _digest, _execute, _model_receipt, _registry

USAGE = {
    "cost_microusd": 0,
    "executor_calls": 1,
    "model_calls": 1,
    "network_requests": 0,
}

def _invoke(skill, inputs: Mapping[str, object], *, source: str = SOURCE_SNAPSHOT):
    return _execute(skill, inputs, source=source)["outputs"]


def _design_review_inputs(artifacts: Mapping[str, object]) -> dict[str, object]:
    return {
        "candidate_sha256": artifacts["candidate_sha"],
        "method_sha256": artifacts["method_sha"],
        "experiment_plan_sha256": artifacts["experiment_sha"],
        "evidence_view_sha256": artifacts["view_sha"],
        "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
        "previous_review_budget_sha256": "0" * 64,
    }


def _review_design_twice(registry, artifacts):
    first = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )
    second_inputs = _design_review_inputs(artifacts)
    second_inputs["previous_review_budget_sha256"] = first[
        "review_budget_sha256"
    ]
    second = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        second_inputs,
    )
    return first, second


def test_scientific_implementation_review_can_redesign_the_experiment() -> None:
    workspace = MemoryWorkspace()
    artifacts = _complete_base_artifacts(workspace)
    card = compile_complete_execution_card(
        candidate_sha256=artifacts["candidate_sha"],
        method_sha256=artifacts["method_sha"],
        evidence_view_sha256=artifacts["view_sha"],
        experiment_plan=artifacts["experiment"],
    )
    card_sha = workspace.write_json(card)["sha256"]
    body = {
        "schema_version": IMPLEMENTATION_REVIEW_SCHEMA,
        "source_state_ref": StateRef("proposal-fixture", 1, SOURCE_SNAPSHOT).as_dict(),
        "implementation_sha256": "8" * 64,
        "execution_card_sha256": card_sha,
        "reviewer_identity": REVIEWER_IDENTITY,
        "reviewer_receipt_sha256": "9" * 64,
        "verdict": "revision_required",
        "issues": [{
            "code": "comparator_mismatch",
            "message": "The implemented comparator changes the scientific contrast.",
            "scientific_change": True,
            "paths": ["experiment.py"],
        }],
        "created_at": "2026-09-09T00:00:00Z",
    }
    review = validate_implementation_review({
        **body,
        "review_id": "implementation-review-" + canonical_sha256(body),
    })
    review_sha = workspace.write_json(review)["sha256"]

    class CapturingProposer(FakeProposer):
        feedback = None

        def design_experiment(self, **kwargs):
            self.feedback = kwargs["feedback"]
            return super().design_experiment(**kwargs)

    proposer = CapturingProposer()
    outputs = _invoke(
        _registry(workspace, proposer=proposer).resolve(
            "proposal.experiment.minimum.design"
        ),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "method_sha256": artifacts["method_sha"],
            "feedback_decision_sha256": "0" * 64,
            "implementation_review_sha256": review_sha,
        },
    )
    assert outputs["experiment_plan_sha256"]
    assert proposer.feedback["source"] == "implementation_review"
    assert proposer.feedback["implementation_review_sha256"] == review_sha

def test_registry_extension_is_public_and_rejects_non_independent_roles() -> None:
    workspace = MemoryWorkspace()
    extended = extend_registry_with_proposal(
        SkillRegistry([FakeSkillAdapter()]),
        workspace=workspace,
        proposer=FakeProposer(),
        reviewer=FakeReviewer(),
    )
    for capability in PROPOSAL_CAPABILITIES:
        assert extended.resolve(capability).skill_spec["capability_id"] == capability
    assert PROPOSAL_EXECUTION_MODES[HYPOTHESIS_SELECT_CAPABILITY] == "policy_choice"

    same_model = FakeReviewer()
    same_model.identity = {**REVIEWER_IDENTITY, "model_id": PROPOSER_IDENTITY["model_id"]}
    with pytest.raises(ArtifactValidationError, match="independent"):
        ProposalDesignCapabilityPack(
            workspace, FakeProposer(), same_model
        ).skills()

def test_rival_hypothesis_preserves_candidate_lineage() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    registry = _registry(workspace)
    first = _invoke(
        registry.resolve(HYPOTHESIS_COMPOSE_CAPABILITY),
        {
            "anchor_sha256": artifacts["anchor_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_set_sha256": "0" * 64,
        },
    )
    rival = _invoke(
        registry.resolve(HYPOTHESIS_RIVAL_CAPABILITY),
        {
            "anchor_sha256": artifacts["anchor_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_set_sha256": first["hypothesis_set_sha256"],
        },
    )

    parent = workspace.read_json(first["candidate_sha256"])
    child = workspace.read_json(rival["candidate_sha256"])
    assert child["parent_candidate_id"] is None
    assert child["revision"] == 1
    assert child["derivation"] == {
        "kind": "rival_of",
        "source_candidate_id": parent["candidate_id"],
        "source_candidate_sha256": _digest(parent),
    }
    assert child["trigger_reason"] == "rival_explanation_required"

    selected = _invoke(
        registry.resolve(HYPOTHESIS_SELECT_CAPABILITY),
        {
            "candidate_sha256": rival["candidate_sha256"],
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_set_sha256": rival["hypothesis_set_sha256"],
        },
    )
    selected_child = workspace.read_json(selected["selected_candidate_sha256"])
    assert selected_child["revision"] == 2
    assert selected_child["parent_candidate_id"] == child["candidate_id"]
    assert selected_child["derivation"] == child["derivation"]

def test_hypothesis_selection_precedes_review_and_persists_role_bindings() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    draft = build_hypothesis_candidate(
        **{
            key: value
            for key, value in artifacts["candidate"].items()
            if key not in {"candidate_id", "schema_version", "status"}
        },
        status="draft",
    )
    draft_set = build_hypothesis_set(
        evidence_view_sha256=_digest(artifacts["view"]),
        candidates=[draft],
        selected_candidate_id=None,
    )
    draft_sha = workspace.write_json(draft)["sha256"]
    set_sha = workspace.write_json(draft_set)["sha256"]
    registry = _registry(workspace)
    selected = _invoke(
        registry.resolve(HYPOTHESIS_SELECT_CAPABILITY),
        {
            "candidate_sha256": draft_sha,
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_set_sha256": set_sha,
        },
    )
    selected_set = validate_hypothesis_set(
        workspace.read_json(selected["selected_hypothesis_set_sha256"])
    )
    selected_candidate = workspace.read_json(selected["selected_candidate_sha256"])
    assert selected_candidate["status"] == "selected"
    assert selected_candidate["revision"] == draft["revision"] + 1
    assert selected_candidate["parent_candidate_id"] == draft["candidate_id"]
    assert selected_candidate["trigger_reason"] == "hypothesis_selected"
    assert selected_candidate["candidate_id"] != draft["candidate_id"]
    assert selected_set["selected_candidate_id"] == selected_candidate["candidate_id"]

    foreign = build_hypothesis_candidate(
        **{
            key: value
            for key, value in draft.items()
            if key not in {"candidate_id", "schema_version", "mechanism"}
        },
        mechanism="A different intervention changes another mechanism.",
    )
    foreign_sha = workspace.write_json(foreign)["sha256"]
    with pytest.raises(ArtifactValidationError, match="not in the set"):
        _invoke(
            registry.resolve(HYPOTHESIS_SELECT_CAPABILITY),
            {
                "candidate_sha256": foreign_sha,
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_set_sha256": set_sha,
            },
        )

    reviewed = _invoke(
        registry.resolve(HYPOTHESIS_REVIEW_CAPABILITY),
        {
            "candidate_sha256": selected["selected_candidate_sha256"],
            "evidence_view_sha256": artifacts["view_sha"],
        },
    )
    review = validate_hypothesis_review(workspace.read_json(reviewed["review_sha256"]))
    assert review["proposer_identity"] == PROPOSER_IDENTITY
    assert review["reviewer_identity"] == REVIEWER_IDENTITY
    assert review["verdict"] == "accepted"

def test_model_receipts_must_match_bound_port_role_and_identity() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)

    proposer = FakeProposer()
    proposer.receipt_identity = {
        **PROPOSER_IDENTITY,
        "provider_endpoint_id": "forged-proposer-endpoint",
    }
    with pytest.raises(ArtifactValidationError, match="receipt identity differs"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(METHOD_DESIGN_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
                "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
            },
        )

    proposer = FakeProposer()
    proposer.model = type("ModelState", (), {})()
    failed_skill = _registry(workspace, proposer=proposer).resolve(
        HYPOTHESIS_COMPOSE_CAPABILITY
    )
    proposer.model.last_receipt = _model_receipt(
        {**PROPOSER_IDENTITY, "model_id": "forged-model"},
        role="research_proposer",
        label="failed_model_call",
    )
    proposer.model.last_usage = dict(USAGE)
    with pytest.raises(ArtifactValidationError, match="receipt identity differs"):
        failed_skill.failed_model_call()

    proposer = FakeProposer()
    proposer.receipt_override = _model_receipt(
        PROPOSER_IDENTITY,
        role="research_proposer",
        label="underreported-cost",
        cost_microusd=17,
    )
    with pytest.raises(ArtifactValidationError, match="provider receipt"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(METHOD_DESIGN_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
                "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
            },
        )

    proposer = FakeProposer()
    proposer.receipt_override = build_research_model_call(
        role="research_proposer",
        endpoint_id=PROPOSER_IDENTITY["provider_endpoint_id"],
        configured_model=PROPOSER_IDENTITY["model_id"],
        response_model=PROPOSER_IDENTITY["model_id"],
        request_sha256="6" * 64,
        response_sha256="7" * 64,
        input_tokens=1,
        output_tokens=1,
        cost_status="unpriced_authorized",
        cost_microusd=None,
        pricing_source=None,
        status="completed",
    )
    unpriced_result = _execute(
        _registry(workspace, proposer=proposer).resolve(METHOD_DESIGN_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
            "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
        },
    )
    unpriced_receipts = [
        workspace.read_json(digest)
        for digest in unpriced_result["output_artifact_sha256"]
        if workspace.read_json(digest).get("cost_status")
        == "unpriced_authorized"
    ]
    assert len(unpriced_receipts) == 1
    assert unpriced_receipts[0]["cost_microusd"] is None
    assert unpriced_result["usage"]["cost_microusd"] == 0

def test_reviewer_receipts_are_bound_and_co_referenced() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    registry = _registry(workspace)
    hypothesis_result = _execute(
        registry.resolve(HYPOTHESIS_REVIEW_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
        },
    )
    review = validate_hypothesis_review(
        workspace.read_json(hypothesis_result["outputs"]["review_sha256"])
    )
    assert review["reviewer_receipt_sha256"] in hypothesis_result[
        "output_artifact_sha256"
    ]
    assert workspace.read_json(review["reviewer_receipt_sha256"])[
        "role"
    ] == "research_reviewer"

    design_result = _execute(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )
    ledger = validate_proposal_issue_ledger(
        workspace.read_json(design_result["outputs"]["ledger_sha256"])
    )
    assert ledger["reviewer_receipt_sha256"] in design_result[
        "output_artifact_sha256"
    ]
    assert workspace.read_json(ledger["reviewer_receipt_sha256"])[
        "role"
    ] == "research_reviewer"

def test_model_payloads_reject_unknown_reserved_and_wrong_typed_fields() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)

    proposer = FakeProposer()
    proposer.hypothesis_extra = {"candidate_id": "forged-candidate"}
    with pytest.raises(ArtifactValidationError, match="output fields are invalid"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(
                HYPOTHESIS_COMPOSE_CAPABILITY
            ),
            {
                "anchor_sha256": artifacts["anchor_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_set_sha256": "0" * 64,
            },
        )

    proposer = FakeProposer()
    proposer.method_extra = {"method_id": "forged-method"}
    with pytest.raises(ArtifactValidationError, match="output fields are invalid"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(METHOD_DESIGN_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
                "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
            },
        )

    proposer = FakeProposer()
    proposer.experiment_extra = {"plan_id": "forged-plan"}
    with pytest.raises(ArtifactValidationError, match="output fields are invalid"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(
                "proposal.experiment.minimum.design"
            ),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "method_sha256": artifacts["method_sha"],
                "feedback_decision_sha256": "0" * 64,
                "implementation_review_sha256": "0" * 64,
            },
        )

    proposer = FakeProposer()
    proposer.method_extra = {"inputs": "not-a-list"}
    with pytest.raises(ArtifactValidationError, match="MethodDesign inputs"):
        _invoke(
            _registry(workspace, proposer=proposer).resolve(METHOD_DESIGN_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
                "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
            },
        )

    reviewer = FakeReviewer()
    reviewer.hypothesis_payload["candidate_id"] = "forged-candidate"
    with pytest.raises(ArtifactValidationError, match="reviewer output is invalid"):
        _invoke(
            _registry(workspace, reviewer=reviewer).resolve(
                HYPOTHESIS_REVIEW_CAPABILITY
            ),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
            },
        )

    reviewer = FakeReviewer()
    reviewer.receipt_role = "research_proposer"
    with pytest.raises(ArtifactValidationError, match="receipt identity differs"):
        _invoke(
            _registry(workspace, reviewer=reviewer).resolve(
                HYPOTHESIS_REVIEW_CAPABILITY
            ),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
            },
        )

    proposer = FakeProposer()
    skill = _registry(workspace, proposer=proposer).resolve(
        HYPOTHESIS_COMPOSE_CAPABILITY
    )
    proposer.identity = {**PROPOSER_IDENTITY, "adapter_id": "forged-adapter"}
    with pytest.raises(ArtifactValidationError, match="identity drifted"):
        _invoke(
            skill,
            {
                "anchor_sha256": artifacts["anchor_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_set_sha256": "0" * 64,
            },
        )

def test_reviewer_findings_are_mapped_by_code_and_ledger_binds_roles() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    reviewer = FakeReviewer()
    reviewer.design_findings = [
        {
            "rule_id": "method_error",
            "evidence_ids": ["evidence-fixture"],
            "message": "The intervention location is ambiguous.",
        }
    ]
    skill = _registry(workspace, reviewer=reviewer).resolve(DESIGN_REVIEW_CAPABILITY)
    outputs = _invoke(
        skill,
        _design_review_inputs(artifacts),
    )
    ledger = validate_proposal_issue_ledger(
        workspace.read_json(outputs["ledger_sha256"])
    )
    issue = ledger["issues"][0]
    assert issue["failure_class"] == "method_error"
    assert issue["required_action"] == "revise"
    assert issue["target_paths"] == [
        "/method/baseline_difference",
        "/method/formalism",
        "/method/intervention_location",
        "/method/mechanism",
    ]
    assert ledger["proposer_identity"] == PROPOSER_IDENTITY
    assert ledger["reviewer_identity"] == REVIEWER_IDENTITY

    reviewer.design_findings[0]["failure_class"] = "hard_blocker"
    with pytest.raises(ArtifactValidationError, match="finding fields are invalid"):
        _invoke(
            skill,
            _design_review_inputs(artifacts),
        )


def test_review_budget_is_persistent_and_adjudication_uses_independent_model() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    reviewer = FakeReviewer()
    reviewer.design_findings = [
        {
            "rule_id": "method_error",
            "evidence_ids": ["evidence-fixture"],
            "message": "The intervention location is ambiguous.",
        }
    ]
    registry = _registry(workspace, reviewer=reviewer)

    first, second = _review_design_twice(registry, artifacts)
    first_budget = validate_proposal_review_budget(
        workspace.read_json(first["review_budget_sha256"])
    )
    second_budget = validate_proposal_review_budget(
        workspace.read_json(second["review_budget_sha256"])
    )
    assert first_budget["design_review_round"] == 1
    assert first_budget["revision_budget_exhausted"] is False
    assert first_budget["new_issue_count"] == 1
    assert first_budget["issue_delta"] == 1
    assert second_budget["design_review_round"] == 2
    assert second_budget["revision_budget_exhausted"] is True
    assert second_budget["new_issue_count"] == 0
    assert second_budget["resolved_issue_count"] == 0
    assert second_budget["issue_delta"] == 0
    assert second_budget["issue_fingerprints"] == first_budget[
        "issue_fingerprints"
    ]

    adjudicated = _invoke(
        registry.resolve(PROPOSAL_ADJUDICATE_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "method_sha256": artifacts["method_sha"],
            "experiment_plan_sha256": artifacts["experiment_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "ledger_sha256": second["ledger_sha256"],
            "review_budget_sha256": second["review_budget_sha256"],
        },
    )
    adjudication = validate_proposal_adjudication(
        workspace.read_json(adjudicated["adjudication_sha256"])
    )
    assert adjudication["decision"] == "accept_limited"
    assert adjudication["review_budget_sha256"] == second[
        "review_budget_sha256"
    ]
    assert workspace.read_json(adjudication["reviewer_receipt_sha256"])[
        "role"
    ] == "research_reviewer"
    diagnostic = workspace.read_json(
        adjudicated["diagnostic_experiment_sha256"]
    )
    assert diagnostic["claim"].startswith(
        "This is a bounded execution diagnostic."
    )


def test_adjudicator_cannot_downgrade_hard_blocker() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    reviewer = FakeReviewer()
    reviewer.design_findings = [
        {
            "rule_id": "hard_blocker",
            "evidence_ids": [],
            "message": "The claim cannot be tested with the available sources.",
        }
    ]
    registry = _registry(workspace, reviewer=reviewer)
    _, second = _review_design_twice(registry, artifacts)

    with pytest.raises(
        ArtifactValidationError, match="cannot downgrade a hard blocker"
    ):
        _invoke(
            registry.resolve(PROPOSAL_ADJUDICATE_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "method_sha256": artifacts["method_sha"],
                "experiment_plan_sha256": artifacts["experiment_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "ledger_sha256": second["ledger_sha256"],
                "review_budget_sha256": second["review_budget_sha256"],
            },
        )


def test_cross_artifact_drift_stops_before_review_and_card_compile() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    reviewer = FakeReviewer()
    foreign_method = build_method_design(
        **{
            key: value
            for key, value in artifacts["method"].items()
            if key not in {"method_id", "schema_version", "candidate_sha256"}
        },
        candidate_sha256="9" * 64,
    )
    foreign_sha = workspace.write_json(foreign_method)["sha256"]
    registry = _registry(workspace, reviewer=reviewer)
    common = {
        "candidate_sha256": artifacts["candidate_sha"],
        "method_sha256": foreign_sha,
        "experiment_plan_sha256": artifacts["experiment_sha"],
        "evidence_view_sha256": artifacts["view_sha"],
        "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
        "previous_review_budget_sha256": "0" * 64,
    }
    with pytest.raises(ArtifactValidationError, match="another hypothesis"):
        _invoke(registry.resolve(DESIGN_REVIEW_CAPABILITY), common)
    assert reviewer.design_calls == 0
    with pytest.raises(ArtifactValidationError, match="another hypothesis"):
        _invoke(
            registry.resolve(EXECUTION_CARD_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "method_sha256": foreign_sha,
                "experiment_plan_sha256": artifacts["experiment_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
            },
        )

def test_sparse_revision_preserves_unowned_state_and_keeps_issues_open() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    proposer = FakeProposer()
    proposer.operations = [
        {
            "path": "/method/intervention_location",
            "value": "At every third inference step.",
        }
    ]
    reviewer = FakeReviewer()
    reviewer.design_findings = [
        {
            "rule_id": "method_error",
            "evidence_ids": ["evidence-fixture"],
            "message": "The intervention location is ambiguous.",
        }
    ]
    registry = _registry(workspace, proposer=proposer, reviewer=reviewer)
    reviewed = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )
    revised = _invoke(
        registry.resolve(DESIGN_REVISE_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "method_sha256": artifacts["method_sha"],
            "experiment_plan_sha256": artifacts["experiment_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "ledger_sha256": reviewed["ledger_sha256"],
            "strategy_code": 1,
        },
    )
    assert revised["revised_candidate_sha256"] == artifacts["candidate_sha"]
    revised_method = workspace.read_json(revised["revised_method_sha256"])
    assert revised_method["evidence_ids"] == artifacts["method"]["evidence_ids"]
    assert revised_method["evidence_view_sha256"] == artifacts["method"]["evidence_view_sha256"]
    pending = validate_proposal_issue_ledger(
        workspace.read_json(revised["ledger_sha256"])
    )
    assert pending["proposer_identity"] == PROPOSER_IDENTITY
    assert pending["reviewer_identity"] == REVIEWER_IDENTITY
    assert {item["status"] for item in pending["issues"]} == {"open"}

    proposer.operations = [
        {"path": "/method/evidence_ids", "value": ["invented-evidence"]}
    ]
    with pytest.raises(ArtifactValidationError, match="issue-owned surface"):
        _invoke(
            registry.resolve(DESIGN_REVISE_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "method_sha256": artifacts["method_sha"],
                "experiment_plan_sha256": artifacts["experiment_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "ledger_sha256": reviewed["ledger_sha256"],
                "strategy_code": 1,
            },
        )

    proposer.operations = [
        {
            "path": "/method/intervention_location",
            "value": "At every third inference step.",
            "candidate_sha256": artifacts["candidate_sha"],
        }
    ]
    with pytest.raises(ArtifactValidationError, match="operation fields are invalid"):
        _invoke(
            registry.resolve(DESIGN_REVISE_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "method_sha256": artifacts["method_sha"],
                "experiment_plan_sha256": artifacts["experiment_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "ledger_sha256": reviewed["ledger_sha256"],
                "strategy_code": 1,
            },
        )

    original_ledger = validate_proposal_issue_ledger(
        workspace.read_json(reviewed["ledger_sha256"])
    )
    stale_ledger = build_proposal_issue_ledger(
        candidate_sha256=original_ledger["candidate_sha256"],
        review_sha256="f" * 64,
        proposer_identity=original_ledger["proposer_identity"],
        reviewer_identity=original_ledger["reviewer_identity"],
        reviewer_receipt_sha256=original_ledger["reviewer_receipt_sha256"],
        issues=original_ledger["issues"],
    )
    stale_ledger_sha = workspace.write_json(stale_ledger)["sha256"]
    with pytest.raises(ArtifactValidationError, match="stale or cross-bound"):
        _invoke(
            registry.resolve(DESIGN_REVISE_CAPABILITY),
            {
                "candidate_sha256": artifacts["candidate_sha"],
                "method_sha256": artifacts["method_sha"],
                "experiment_plan_sha256": artifacts["experiment_sha"],
                "evidence_view_sha256": artifacts["view_sha"],
                "ledger_sha256": stale_ledger_sha,
                "strategy_code": 1,
            },
        )


def test_design_revision_handles_owned_issue_without_claiming_evidence_gap_closed() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    proposer = FakeProposer()
    proposer.operations = [
        {
            "path": "/experiment/success_rule",
            "value": "Accept only when the paired development error is lower under identical controls.",
        }
    ]
    reviewer = FakeReviewer()
    reviewer.design_findings = [
        {
            "rule_id": "method_evidence_gap",
            "evidence_ids": ["evidence-fixture"],
            "message": "The online estimator still needs direct supporting evidence.",
        },
        {
            "rule_id": "experiment_unidentifiable",
            "evidence_ids": [],
            "message": "The experiment decision rule is not yet identifiable.",
        },
    ]
    registry = _registry(workspace, proposer=proposer, reviewer=reviewer)
    reviewed = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )

    revised = _invoke(
        registry.resolve(DESIGN_REVISE_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "method_sha256": artifacts["method_sha"],
            "experiment_plan_sha256": artifacts["experiment_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "ledger_sha256": reviewed["ledger_sha256"],
            "strategy_code": 2,
        },
    )

    pending = validate_proposal_issue_ledger(workspace.read_json(revised["ledger_sha256"]))
    assert {item["required_action"] for item in pending["issues"]} == {
        "request_evidence",
        "revise",
    }
    assert {item["status"] for item in pending["issues"]} == {"open"}
    revised_experiment = workspace.read_json(revised["revised_experiment_sha256"])
    assert revised_experiment["success_rule"].startswith("Accept only when")

def test_package_requires_accepted_hypothesis_and_fresh_clean_design_review() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    reviewer = FakeReviewer()
    registry = _registry(workspace, reviewer=reviewer)
    reviewed = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )
    card = _invoke(
        registry.resolve(EXECUTION_CARD_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "method_sha256": artifacts["method_sha"],
            "experiment_plan_sha256": artifacts["experiment_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
        },
    )
    package_inputs = {
        "anchor_sha256": artifacts["anchor_sha"],
        "candidate_sha256": artifacts["candidate_sha"],
        "design_ledger_sha256": reviewed["ledger_sha256"],
        "evidence_view_sha256": artifacts["view_sha"],
        "execution_card_sha256": card["execution_card_sha256"],
        "experiment_plan_sha256": artifacts["experiment_sha"],
        "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
        "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
        "method_sha256": artifacts["method_sha"],
    }
    packaged = _invoke(registry.resolve(PACKAGE_PROJECT_CAPABILITY), package_inputs)
    package = validate_agent_proposal_package(
        workspace.read_json(packaged["proposal_package_sha256"])
    )
    assert package["hypothesis_review_sha256"] == artifacts["hypothesis_review_sha"]
    assert package["design_ledger_sha256"] == reviewed["ledger_sha256"]

    rejected_review = build_hypothesis_review(
        candidate_sha256=_digest(artifacts["candidate"]),
        evidence_view_sha256=_digest(artifacts["view"]),
        proposer_identity=PROPOSER_IDENTITY,
        reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256=artifacts["hypothesis_review"][
            "reviewer_receipt_sha256"
        ],
        verdict="revision_required",
        issues=[
            {
                "rule_id": "hypothesis_overclaim",
                "failure_class": "overclaim",
                "target_paths": [
                    "/hypothesis/observable_prediction",
                    "/hypothesis/scope",
                ],
                "evidence_ids": [],
                "message": "The scope is too broad.",
            }
        ],
    )
    rejected_sha = workspace.write_json(rejected_review)["sha256"]
    with pytest.raises(ArtifactValidationError, match="accepted selected hypothesis"):
        _invoke(
            registry.resolve(PACKAGE_PROJECT_CAPABILITY),
            {**package_inputs, "hypothesis_review_sha256": rejected_sha},
        )

    reviewer.design_findings = [
        {
            "rule_id": "experiment_unidentifiable",
            "evidence_ids": [],
            "message": "The comparator is not uniquely identified.",
        }
    ]
    open_review = _invoke(
        registry.resolve(DESIGN_REVIEW_CAPABILITY),
        _design_review_inputs(artifacts),
    )
    with pytest.raises(ArtifactValidationError, match="clean independently reviewed"):
        _invoke(
            registry.resolve(PACKAGE_PROJECT_CAPABILITY),
            {**package_inputs, "design_ledger_sha256": open_review["ledger_sha256"]},
        )

def test_method_design_requires_selected_accepted_hypothesis() -> None:
    workspace = MemoryWorkspace()
    artifacts = _base_artifacts(workspace)
    registry = _registry(workspace)
    outputs = _invoke(
        registry.resolve(METHOD_DESIGN_CAPABILITY),
        {
            "candidate_sha256": artifacts["candidate_sha"],
            "evidence_view_sha256": artifacts["view_sha"],
            "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
            "hypothesis_set_sha256": artifacts["hypothesis_set_sha"],
        },
    )
    assert outputs["method_sha256"]

    draft = build_hypothesis_candidate(
        **{
            key: value
            for key, value in artifacts["candidate"].items()
            if key not in {"candidate_id", "schema_version", "status"}
        },
        status="draft",
    )
    draft_sha = workspace.write_json(draft)["sha256"]
    draft_set_sha = workspace.write_json(
        build_hypothesis_set(
            evidence_view_sha256=_digest(artifacts["view"]),
            candidates=[draft],
            selected_candidate_id=None,
        )
    )["sha256"]
    with pytest.raises(ArtifactValidationError, match="selected, accepted"):
        _invoke(
            registry.resolve(METHOD_DESIGN_CAPABILITY),
            {
                "candidate_sha256": draft_sha,
                "evidence_view_sha256": artifacts["view_sha"],
                "hypothesis_review_sha256": artifacts["hypothesis_review_sha"],
                "hypothesis_set_sha256": draft_set_sha,
            },
        )
