from __future__ import annotations

from pathlib import Path

from edara.agent.contracts import canonical_json_bytes
from edara.agent.paper_phase import (
    MANUSCRIPT_SECTIONS,
    PAPER_MANUSCRIPT_SCHEMA,
    PAPER_MATERIALS_SCHEMA,
    build_paper_materials,
    manuscript_tex,
    paper_evidence_issues,
    validate_paper_manuscript,
    validate_paper_materials,
    validate_paper_review,
)
from edara.agent.paper_skills import PAPER_REVIEW_CAPABILITY, PaperModelPort, PaperReviewSkill
from edara.agent.paper_skills import PaperExportSkill
from edara.agent.proposal_skills import _ProposalSkill
from edara.agent.runtime_config import (
    PAPER_SCHEMA,
    validate_config,
)
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import StateRef
from proposal_fixture import MemoryWorkspace, REVIEWER_IDENTITY, SOURCE_SNAPSHOT, _model_receipt, _digest


def _paper_payload():
    card = {
        "schema_version": "edara.diagnostic-execution-card/v2",
        "research_question": "Does correction reduce accumulated error?",
        "non_goals": ["No deployment-scale claim."],
    }
    result = {
        "schema_version": "edara.experiment-result/v3",
        "execution_card_sha256": _digest(card),
        "measurements": [{"metric": "error", "value": 0.1, "unit": "1"}],
    }
    review = {
        "schema_version": "edara.experiment-result-review/v1",
        "result_sha256": _digest(result),
        "verdict": "supports",
        "findings": ["The fixed local comparison supports the mechanism."],
        "limitations": ["Only the development subset was used."],
    }
    evidence_view = {
        "schema_version": "edara.proposal-evidence-view/v3",
        "materials": [
            {
                "title": "Prior work",
                "source_locator": "https://arxiv.org/abs/1234.5678",
                "source_quote": "Prior work reports error accumulation.",
                "summary": "Prior work reports error accumulation.",
                "kind": "technical_atom",
                "scientific_status": "accepted",
                "material_id": "material-1",
            }
        ],
    }
    return {
        "state_ref": StateRef("paper-fixture", 1, SOURCE_SNAPSHOT).as_dict(),
        "materials": [
            {"ref": {"sha256": _digest(evidence_view)}, "value": evidence_view},
            {"ref": {"sha256": _digest(card)}, "value": card},
            {"ref": {"sha256": _digest(result)}, "value": result},
            {"ref": {"sha256": _digest(review)}, "value": review},
        ],
    }


def _manuscript(materials, *, evidence=None):
    body = {
        "source_state_ref": materials["source_state_ref"],
        "materials_sha256": _digest(materials),
        "language": "en",
        "title": "A bounded correction reduces accumulated error",
        "abstract": "A fixed local comparison evaluates the correction.",
        "sections": {name: f"Content for {name}." for name in MANUSCRIPT_SECTIONS},
        "claims": [
            {
                "claim_id": "claim-1",
                "text": "The corrected condition reduced the measured error.",
                "status": "supported",
                "evidence_sha256": list(evidence or []),
                "citation_ids": [materials["sources"][0]["source_id"]],
            }
        ],
    }
    from edara.agent.experiment_cycle import _content_id
    return validate_paper_manuscript({
        "schema_version": PAPER_MANUSCRIPT_SCHEMA,
        "manuscript_id": _content_id("paper-manuscript", body),
        **body,
    })


def test_paper_materials_and_manuscript_bind_existing_results():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    assert materials["schema_version"] == PAPER_MATERIALS_SCHEMA
    assert materials["results"][0]["result"]["measurements"][0]["value"] == 0.1
    manuscript = _manuscript(materials, evidence=[materials["results"][0]["result_sha256"]])
    assert paper_evidence_issues(manuscript, materials) == []
    latex, bib = manuscript_tex(manuscript, materials["sources"])
    assert "\\section{Results}" in latex
    assert "@misc" in bib


def test_paper_claim_without_committed_evidence_is_rejected():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=["f" * 64])
    issues = paper_evidence_issues(manuscript, materials)
    assert any(issue["kind"] == "unsupported_claim" for issue in issues)


class _AcceptedReviewerModel:
    def __init__(self):
        self.receipt = _model_receipt(REVIEWER_IDENTITY, role="research_scientific_reviewer",
                                      label="paper-review")

    def call(self, *, system, prompt):
        assert "independent scientific paper reviewer" in system
        return (
            {"verdict": "accepted", "issues": [], "checked_claim_ids": ["claim-1"]},
            self.receipt,
            {"cost_microusd": 0, "executor_calls": 1, "model_calls": 1, "network_requests": 0},
        )


def test_paper_review_is_independent_and_rejects_unbound_claims():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[])
    workspace = MemoryWorkspace()
    manuscript_ref = workspace.write_json(manuscript)
    materials_ref = workspace.write_json(materials)
    skill = PaperReviewSkill(
        workspace,
        PaperModelPort(_AcceptedReviewerModel(), REVIEWER_IDENTITY, role="scientific_reviewer"),
    )
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=StateRef("paper-fixture", 1, SOURCE_SNAPSHOT).as_dict(),
        plan_node_id="paper-review-node",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs={"manuscript_sha256": manuscript_ref["sha256"],
                "paper_materials_sha256": materials_ref["sha256"]},
        created_at="2026-09-14T00:00:00Z",
    )
    result = skill.execute(invocation)
    review = validate_paper_review(workspace.read_json(result["outputs"]["paper_review_sha256"]))
    assert result["outputs"]["accepted"] is False
    assert review["verdict"] == "revision_required"
    assert review["issues"][0]["kind"] == "unsupported_claim"


def test_v11_config_requires_explicit_paper_compiler(tmp_path):
    from edara.agent.runtime_config import template

    config = template(
        "exploratory-experiment",
        joint_review=True,
        coding_container=True,
        grouped_measurements=True,
        repairable_measurements=True,
        separated_qualification=True,
        continuous_research=True,
        paper_phase=True,
    )
    config["network"]["mode"] = "offline"
    config["memory"]["mode"] = "lexical_baseline"
    config["experiment"]["resource_root"] = str(tmp_path / "resources")
    compiler = tmp_path / "tectonic.exe"
    compiler.write_bytes(b"fixture")
    config["paper"]["tectonic_executable"] = str(compiler)
    validated = validate_config(config, target="exploratory-experiment")
    assert validated["schema_version"] == PAPER_SCHEMA
    config["paper"]["tectonic_executable"] = None
    import pytest
    with pytest.raises(Exception, match="Paper runtime"):
        validate_config(config, target="exploratory-experiment")


class _PaperWorkspace(MemoryWorkspace):
    def __init__(self, run_dir):
        super().__init__()
        self.store = type("Store", (), {"run_dir": run_dir, "view": lambda self, ref: None})()

    def write_bytes(self, data, *, suffix):
        return {
            "path": f"fixture/{suffix}/{len(data)}",
            "sha256": __import__("hashlib").sha256(data).hexdigest(),
            "size_bytes": len(data),
        }


def test_paper_export_compiles_pdf_with_tectonic(tmp_path, monkeypatch):
    import os
    import pytest

    compiler = Path(os.environ.get("EDARA_TECTONIC_EXECUTABLE", ""))
    if not compiler.is_file():
        pytest.skip("Tectonic is not configured for this test session.")
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["results"][0]["result_sha256"]])
    workspace = _PaperWorkspace(tmp_path / "run")
    materials_ref = workspace.write_json(materials)
    manuscript_ref = workspace.write_json(manuscript)
    receipt_ref = workspace.write_json(_model_receipt(
        REVIEWER_IDENTITY, role="research_scientific_reviewer", label="paper-export-review"))
    review_body = {
        "source_state_ref": manuscript["source_state_ref"],
        "manuscript_sha256": manuscript_ref["sha256"],
        "materials_sha256": materials_ref["sha256"],
        "reviewer_identity": dict(REVIEWER_IDENTITY),
        "reviewer_receipt_sha256": receipt_ref["sha256"],
        "verdict": "accepted",
        "issues": [],
        "checked_claim_ids": ["claim-1"],
        "created_at": "2026-09-14T00:00:00Z",
    }
    from edara.agent.experiment_cycle import _content_id
    from edara.agent.paper_phase import PAPER_REVIEW_SCHEMA, validate_paper_review
    review = validate_paper_review({
        "schema_version": PAPER_REVIEW_SCHEMA,
        "review_id": _content_id("paper-review", review_body),
        **review_body,
    })
    review_ref = workspace.write_json(review)
    monkeypatch.setattr(
        "edara.agent.paper_skills.paper_runtime_config",
        lambda view: {"tectonic_executable": str(compiler)},
    )
    skill = PaperExportSkill(workspace)
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=manuscript["source_state_ref"],
        plan_node_id="paper-export-node",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs={
            "manuscript_sha256": manuscript_ref["sha256"],
            "paper_materials_sha256": materials_ref["sha256"],
            "paper_review_sha256": review_ref["sha256"],
        },
        created_at="2026-09-14T00:00:01Z",
    )
    result = skill.execute(invocation)
    pdf = workspace.store.run_dir / "reports" / (
        "paper-" + manuscript_ref["sha256"][:12]
    ) / "paper.pdf"
    assert pdf.is_file() and pdf.stat().st_size > 0
