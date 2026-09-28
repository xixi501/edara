from __future__ import annotations

import json
import hashlib
from copy import deepcopy
import pytest
from edara.agent.proposal_model_ports import (
    ProposalModelProposer,
    ProposalModelReviewer,
)
from edara.agent.proposal_contracts import build_proposal_model_input, validate_proposal_evidence_view
from edara.agent.contracts import canonical_json_bytes
from edara.agent.research_context import request_token_upper_bound
from edara.agent.proposal_skills import HYPOTHESIS_COMPOSE_CAPABILITY, DESIGN_REVIEW_CAPABILITY
from edara.errors import ArtifactValidationError
import proposal_fixture

FIXTURE = vars(proposal_fixture)


class JSONTransport:
    def __init__(self, delegate):
        self.delegate = delegate
        self.calls = []
        self.invalid_envelope = False

    def call(self, *, system, prompt):
        request = json.loads(prompt)
        self.calls.append((system, request))
        operation = request["operation"]
        method = "revise_linked" if operation == "revise_linked_design" else operation
        payload, receipt, usage = getattr(self.delegate, method)(**request["inputs"])
        self.last_receipt, self.last_usage = deepcopy(receipt), deepcopy(usage)
        if operation == "review_design":
            payload = {"issues": payload}
        if self.invalid_envelope:
            payload = {"accepted": True}
        return payload, receipt, usage


def setup_ports():
    workspace = FIXTURE["MemoryWorkspace"]()
    artifacts = FIXTURE["_joint_base_artifacts"](workspace)
    proposer = ProposalModelProposer(JSONTransport(FIXTURE["FakeProposer"]()), FIXTURE["PROPOSER_IDENTITY"])
    reviewer = ProposalModelReviewer(JSONTransport(FIXTURE["FakeReviewer"]()), FIXTURE["REVIEWER_IDENTITY"])
    return workspace, artifacts, proposer, reviewer


@pytest.mark.parametrize("operation", [
    "compose_hypothesis", "design_method", "design_experiment", "review_design",
])
def test_model_ports_preserve_inputs_and_metered_results(operation):
    _, a, proposer, reviewer = setup_ports()
    arguments = {
        "compose_hypothesis": {"anchor": a["anchor"], "evidence_view": a["view"], "parent": a["candidate"],
                               "trigger_reason": "rival_explanation_required"},
        "design_method": {"candidate": a["candidate"], "evidence_view": a["view"]},
        "design_experiment": {"candidate": a["candidate"], "method": a["method"]},
        "review_design": {"candidate": a["candidate"], "method": a["method"], "experiment": a["experiment"],
                          "evidence_view": a["view"]},
    }[operation]
    original = deepcopy(arguments)
    port = reviewer if operation.startswith("review_") else proposer
    payload, receipt, usage = getattr(port, operation)(**arguments)
    assert arguments == original
    assert len(port.model.calls) == 1
    system, request = port.model.calls[0]
    expected_inputs = deepcopy(original)
    if "evidence_view" in expected_inputs:
        expected_inputs["evidence_view"] = build_proposal_model_input(
            expected_inputs["evidence_view"]
        )
    assert request["inputs"] == expected_inputs
    assert "source quotations" in system
    assert receipt == port.model.last_receipt
    assert usage == port.model.last_usage
    assert receipt["role"] == ("research_reviewer" if port is reviewer else "research_proposer")
    if operation == "review_design":
        assert isinstance(payload, list)
        assert "Review the candidate, method and experiment jointly" in request["instruction"]
    if "evidence_view" in arguments:
        source = a["view"]["evidence"][0]
        projected = request["inputs"]["evidence_view"]["evidence"][0]
        assert projected["source_statement"] == source["source_statement"]
        assert projected["need"] == "direct_validation"
        assert projected["source_quote_sha256"] == source["source_quote_sha256"]
        assert projected["quote_is_statement"] is True
        assert "complete direct source binding" in request["instruction"]
    if operation == "design_experiment":
        contract = request["output_contract"]
        assert "dataset, model, code, evaluator, dependency, or input" in contract["assets"]
        assert "local, public_https, github, huggingface, or generated" in contract["assets"]
        assert "cpu, gpu, memory, vram, disk, or duration" in contract["resource_requirements"]
        assert "produced_by must reference a procedure step_id" in contract["expected_artifacts"]
        assert "1 to 16" in contract["seeds"]
        assert "1 to 64" in contract["repetitions"]


def test_run07_shape_projection_fits_without_sharding():
    """The v4 reference-heavy shape must fit after deterministic projection."""
    workspace = FIXTURE["MemoryWorkspace"]()
    source = FIXTURE["_joint_base_artifacts"](workspace)["view"]
    template = source["evidence"][0]
    rows = [dict(template, evidence_id=f"evidence-fixture-{index:02d}") for index in range(70)]
    body = dict(source, evidence=rows)
    body.pop("evidence_view_id")
    body["evidence_view_id"] = "proposal-evidence-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    view = validate_proposal_evidence_view(body)
    projected = build_proposal_model_input(view)
    full_request = {"operation": "compose_hypothesis", "inputs": {"evidence_view": view}}
    compact_request = {"operation": "compose_hypothesis", "inputs": {"evidence_view": projected}}
    full_bound = request_token_upper_bound([
        {"role": "system", "content": "Return exactly the requested JSON object."},
        {"role": "user", "content": canonical_json_bytes(full_request).decode("utf-8")},
    ])
    compact_bound = request_token_upper_bound([
        {"role": "system", "content": "Return exactly the requested JSON object."},
        {"role": "user", "content": canonical_json_bytes(compact_request).decode("utf-8")},
    ])
    assert full_bound > 80_000
    assert compact_bound < 80_000
    assert projected["projection_sha256"] == hashlib.sha256(
        canonical_json_bytes({key: value for key, value in projected.items() if key != "projection_sha256"})
    ).hexdigest()
def test_model_ports_flow_through_existing_skills_and_reviewer_rejection():
    workspace, a, proposer, reviewer = setup_ports()
    registry = FIXTURE["_registry"](workspace, proposer=proposer, reviewer=reviewer)
    result = FIXTURE["_execute"](registry.resolve(HYPOTHESIS_COMPOSE_CAPABILITY), {
        "anchor_sha256": a["anchor_sha"], "evidence_view_sha256": a["view_sha"],
        "hypothesis_set_sha256": "0" * 64,
    })
    candidate = workspace.read_json(result["outputs"]["candidate_sha256"])
    assert candidate["status"] == "draft"
    reviewer.model.delegate.design_findings = [{
        "rule_id": "hypothesis_evidence_gap",
        "evidence_ids": [a["view"]["evidence"][0]["evidence_id"]],
        "message": "The quoted evidence does not distinguish the competing causal mechanism.",
    }]
    reviewed = FIXTURE["_execute"](registry.resolve(DESIGN_REVIEW_CAPABILITY), {
        "candidate_sha256": a["candidate_sha"], "evidence_view_sha256": a["view_sha"],
        "method_sha256": a["method_sha"], "experiment_plan_sha256": a["experiment_sha"],
    })
    review = workspace.read_json(reviewed["outputs"]["ledger_sha256"])
    assert not reviewed["outputs"]["accepted"]
    assert review["issues"][0]["failure_class"] == "evidence_gap"
    assert review["reviewer_receipt_sha256"] in reviewed["output_artifact_sha256"]
    assert proposer.model.calls[0][0] != reviewer.model.calls[0][0]
    assert set(reviewer.model.calls[0][1]["inputs"]) == {"candidate", "evidence_view", "method", "experiment"}


def test_invalid_review_envelope_preserves_receipt_without_retry():
    _, a, _, reviewer = setup_ports()
    reviewer.model.invalid_envelope = True
    with pytest.raises(ArtifactValidationError, match="requires exactly"):
        reviewer.review_design(candidate=a["candidate"], method=a["method"],
                               experiment=a["experiment"], evidence_view=a["view"])
    assert len(reviewer.model.calls) == 1
    assert reviewer.model.last_receipt is not None
    assert reviewer.model.last_usage["model_calls"] == 1


def test_linked_revision_model_receives_science_and_responds_to_original_issues():
    _, a, proposer, _ = setup_ports()
    issues = [{"issue_id": "initialization-issue", "message": "Initialize the method.",
               "target_paths": ["/method/formalism"]}]
    payload, receipt, usage = proposer.revise_linked(candidate=a["candidate"], method=a["method"],
        experiment=a["experiment"], issues=issues, strategy="revise_method")
    _, request = proposer.model.calls[0]
    assert request["operation"] == "revise_linked_design"
    assert payload["responses"][0]["issue_id"] == "initialization-issue"
    assert payload["hypothesis"] is None and payload["experiment"] is None
    assert request["inputs"]["candidate"]["falsification_rule"] == a["candidate"]["falsification_rule"]
    assert request["inputs"]["issues"] == issues
    assert receipt == proposer.model.last_receipt
    assert usage == proposer.model.last_usage
