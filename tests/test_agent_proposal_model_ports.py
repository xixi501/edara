from __future__ import annotations

import json
from copy import deepcopy
import pytest
from edara.agent.proposal_model_ports import (
    ProposalModelProposer,
    ProposalModelReviewer,
    proposal_review_evidence_view,
)
from edara.agent.proposal_skills import HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_REVIEW_CAPABILITY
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
        payload, receipt, usage = getattr(self.delegate, operation)(**request["inputs"])
        self.last_receipt, self.last_usage = deepcopy(receipt), deepcopy(usage)
        if operation in {"revise", "review_design"}:
            payload = {"operations" if operation == "revise" else "issues": payload}
        if self.invalid_envelope:
            payload = {"accepted": True}
        return payload, receipt, usage


def setup_ports():
    workspace = FIXTURE["MemoryWorkspace"]()
    artifacts = FIXTURE["_base_artifacts"](workspace)
    proposer = ProposalModelProposer(JSONTransport(FIXTURE["FakeProposer"]()), FIXTURE["PROPOSER_IDENTITY"])
    reviewer = ProposalModelReviewer(JSONTransport(FIXTURE["FakeReviewer"]()), FIXTURE["REVIEWER_IDENTITY"])
    return workspace, artifacts, proposer, reviewer


@pytest.mark.parametrize("operation", [
    "compose_hypothesis", "design_method", "design_experiment", "revise", "review_hypothesis", "review_design",
])
def test_model_ports_preserve_inputs_and_metered_results(operation):
    _, a, proposer, reviewer = setup_ports()
    arguments = {
        "compose_hypothesis": {"anchor": a["anchor"], "evidence_view": a["view"], "parent": a["candidate"],
                               "trigger_reason": "rival_explanation_required"},
        "design_method": {"candidate": a["candidate"], "evidence_view": a["view"]},
        "design_experiment": {"candidate": a["candidate"], "method": a["method"], "feedback": None},
        "revise": {"candidate": a["candidate"], "method": a["method"], "experiment": a["experiment"],
                   "issues": [{"target_paths": ["/method/formalism"]}], "strategy": "repair_method"},
        "review_hypothesis": {"candidate": a["candidate"], "evidence_view": a["view"]},
        "review_design": {"candidate": a["candidate"], "method": a["method"], "experiment": a["experiment"],
                          "evidence_view": a["view"]},
    }[operation]
    original = deepcopy(arguments)
    port = reviewer if operation.startswith("review_") else proposer
    payload, receipt, usage = getattr(port, operation)(**arguments)
    assert arguments == original
    assert len(port.model.calls) == 1
    system, request = port.model.calls[0]
    assert request["inputs"] == original
    assert "source quotations" in system
    assert receipt == port.model.last_receipt
    assert usage == port.model.last_usage
    assert receipt["role"] == ("research_reviewer" if port is reviewer else "research_proposer")
    if operation in {"revise", "review_design"}:
        assert isinstance(payload, list)
    if "evidence_view" in arguments:
        quote = a["view"]["evidence"][0]["source_quote"]
        assert quote == request["inputs"]["evidence_view"]["evidence"][0]["source_quote"]
    if operation == "design_experiment":
        contract = request["output_contract"]
        assert "dataset, model, code, evaluator, dependency, or input" in contract["assets"]
        assert "local, public_https, github, huggingface, or generated" in contract["assets"]
        assert "cpu, gpu, memory, vram, disk, or duration" in contract["resource_requirements"]
        assert "produced_by must reference a procedure step_id" in contract["expected_artifacts"]
        assert "1 to 16" in contract["seeds"]
        assert "1 to 64" in contract["repetitions"]


def test_model_ports_flow_through_existing_skills_and_reviewer_rejection():
    workspace, a, proposer, reviewer = setup_ports()
    registry = FIXTURE["_registry"](workspace, proposer=proposer, reviewer=reviewer)
    result = FIXTURE["_execute"](registry.resolve(HYPOTHESIS_COMPOSE_CAPABILITY), {
        "anchor_sha256": a["anchor_sha"], "evidence_view_sha256": a["view_sha"],
        "hypothesis_set_sha256": "0" * 64,
    })
    candidate = workspace.read_json(result["outputs"]["candidate_sha256"])
    assert candidate["status"] == "draft"
    reviewer.model.delegate.hypothesis_payload = {
        "verdict": "rejected", "issues": [{"rule_id": "hypothesis_evidence_gap",
            "evidence_ids": [a["view"]["evidence"][0]["evidence_id"]],
            "message": "The quoted evidence does not distinguish the competing causal mechanism."}],
    }
    reviewed = FIXTURE["_execute"](registry.resolve(HYPOTHESIS_REVIEW_CAPABILITY), {
        "candidate_sha256": result["outputs"]["candidate_sha256"], "evidence_view_sha256": a["view_sha"],
    })
    review = workspace.read_json(reviewed["outputs"]["review_sha256"])
    assert review["verdict"] == "rejected"
    assert review["issues"][0]["failure_class"] == "evidence_gap"
    assert review["reviewer_receipt_sha256"] in reviewed["output_artifact_sha256"]
    assert proposer.model.calls[0][0] != reviewer.model.calls[0][0]
    assert set(reviewer.model.calls[0][1]["inputs"]) == {"candidate", "evidence_view"}


def test_exploratory_review_projection_keeps_science_without_storage_duplication():
    view = {
        "schema_version": "edara.proposal-evidence-view/v3",
        "evidence_view_id": "view-id",
        "source_state_ref": {"run_id": "run", "sequence": 2, "sha256": "a" * 64},
        "basis_sha256": "b" * 64,
        "evidence_prefix_verdict_sha256": None,
        "evidence": [],
        "materials": [{
            "material_id": "atom-1", "kind": "technical_atom",
            "scientific_status": "accepted", "title": "Paper",
            "summary": "Mechanism summary", "source_quote": "Exact source text",
            "source_locator": "https://example.test/paper",
            "artifact_sha256": "c" * 64, "review_sha256": "d" * 64,
            "content": {
                "schema_version": "edara.technical-atom/v3",
                "mechanism": "Mechanism", "condition": "Condition",
                "limitation_notes": "Limitation", "source_quote": "Exact source text",
                "source_quote_sha256": "e" * 64, "source_char_start": 10,
            },
        }],
    }
    projected = proposal_review_evidence_view(view)
    assert set(projected) == {"schema_version", "source_view_schema", "sources", "materials"}
    assert projected["schema_version"] == "edara.proposal-review-evidence/v1"
    assert projected["sources"] == [{
        "source_id": "source-1", "title": "Paper",
        "source_locator": "https://example.test/paper", "source_quote": "Exact source text",
    }]
    material = projected["materials"][0]
    assert material["material_id"] == "atom-1"
    assert material["scientific_status"] == "accepted"
    assert material["source_id"] == "source-1"
    assert material["summary"] == "Mechanism summary"
    assert material["content"] == {
        "condition": "Condition", "limitation_notes": "Limitation"
    }
    assert "artifact_sha256" not in material and "source_quote_sha256" not in str(projected)
    design = proposal_review_evidence_view(view, design=True)
    assert design["materials"][0]["content"] == {
        "condition": "Condition", "limitation_notes": "Limitation"
    }


@pytest.mark.parametrize("operation", ["revise", "review_design"])
def test_invalid_list_envelopes_preserve_receipt_without_retry(operation):
    _, a, proposer, reviewer = setup_ports()
    port = proposer if operation == "revise" else reviewer
    port.model.invalid_envelope = True
    arguments = {"candidate": a["candidate"], "method": a["method"], "experiment": a["experiment"]}
    arguments.update({"issues": [], "strategy": "repair_method"} if operation == "revise" else {"evidence_view": a["view"]})
    with pytest.raises(ArtifactValidationError, match="requires exactly"):
        getattr(port, operation)(**arguments)
    assert len(port.model.calls) == 1
    assert port.model.last_receipt is not None
    assert port.model.last_usage["model_calls"] == 1
