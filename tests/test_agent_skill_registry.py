import json
from pathlib import Path
import pytest
from edara.agent.research_evidence_skills import LiteratureDiscoveryCapabilityPack, FullTextAtomizationCapabilityPack, EvidenceGraphCapabilityPack
from edara.agent.proposal_skills import (ProposalDesignCapabilityPack, PROPOSAL_CAPABILITIES,
    EXPERIMENT_DESIGN_CAPABILITY, LEGACY_EXPERIMENT_DESIGN_CAPABILITY)
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
from edara.agent.research_capability_routing import build_research_coordinator_registry
from edara.agent.skill import SkillRegistry
from edara.agent.model_capability import _build_probe, validate_model_capability_probe, MODEL_CAPABILITY_PROBE_V2_SCHEMA, RESEARCH_REVIEWER_BASE_URL, RESEARCH_REVIEWER_MODEL
from edara.errors import ArtifactValidationError
import research_fixture as r
import proposal_fixture as p


def test_four_packs_match_registered_specs_and_owners_without_legacy_binding():
    workspace, reviewer = p.MemoryWorkspace(), r.FakeDiscoveryReviewer()
    packs = [LiteratureDiscoveryCapabilityPack(workspace, r.FakeDiscoveryProposer(), r.FakeProviderSearch(), reviewer, reviewer.identity),
        FullTextAtomizationCapabilityPack(workspace, r.FakeAcquisition(), r.FakeAtomProposer(), r.FakeAtomReviewer(), reviewer.identity, object()),
        EvidenceGraphCapabilityPack(workspace, r.FakeEvidenceProposer(), r.FakeEvidenceReviewer(), reviewer.identity),
        ProposalDesignCapabilityPack(workspace, p.FakeProposer(), p.FakeReviewer())]
    skills = [skill for pack in packs for skill in pack.skills()]
    registry = SkillRegistry(skills)
    inventory = json.loads((Path(__file__).resolve().parents[1] / "evaluation/manifests/agent-skill-inventory-v1.json").read_text(encoding="utf8"))
    assert {row["capability_id"]: row["spec"] for row in inventory["skills"]} == {skill.skill_spec["capability_id"]: skill.skill_spec for skill in skills}
    owners = build_research_coordinator_registry()
    assert EXPERIMENT_DESIGN_CAPABILITY in ProposalDesignCoordinator.capability_ids
    assert LEGACY_EXPERIMENT_DESIGN_CAPABILITY not in ProposalDesignCoordinator.capability_ids
    for skill in skills:
        cap = skill.skill_spec["capability_id"]
        assert registry.resolve(cap) is skill
        if cap not in PROPOSAL_CAPABILITIES and cap != LEGACY_EXPERIMENT_DESIGN_CAPABILITY:
            assert cap in owners.owner(cap).capability_ids
    with pytest.raises(ArtifactValidationError, match="not registered"):
        registry.resolve("proposal.evidence.bind")


def test_preserved_probe_contract_does_not_fabricate_success():
    probe = _build_probe(schema_version=MODEL_CAPABILITY_PROBE_V2_SCHEMA, created_at=p.CREATED_AT,
        endpoint_id="zhipu-openai", base_url=RESEARCH_REVIEWER_BASE_URL, configured_model=RESEARCH_REVIEWER_MODEL,
        response_model=None, api_key_env="GLM_API_KEY", response_mode="json_object", thinking_mode="provider_default",
        temperature=1.0, max_tokens=1024, request_sha256="a" * 64, response_sha256="0" * 64,
        input_tokens=0, output_tokens=0, cost_status="unpriced_authorized", status="failed", reason_code="model_output_invalid")
    assert validate_model_capability_probe(probe)["status"] == "failed"
    with pytest.raises(ArtifactValidationError):
        validate_model_capability_probe(probe | {"status": "completed"})
