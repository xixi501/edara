"""Public trust boundaries for report content and live funding."""
import pytest
from pydantic import ValidationError
from edara.framework.domain.live import LiveRunConfig, ModelProfile, PriceProfile
from edara.framework.domain.reporting import QuantityRef, ReportContent, ReportDraft
from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.workspace import Workspace


def test_author_cannot_supply_own_review():
    with pytest.raises(ValidationError):
        ReportDraft(kind="write_report", content=None, review={"report_id": "r", "verdict": "accepted",
            "items": [], "covered_blocks": [], "disclosure_keys": [], "reason": "I approve myself"})


def test_aggregate_cannot_be_relabelled_as_a_unit_quantity():
    with pytest.raises(ValidationError):
        QuantityRef(analysis_id="a", content_hash="hash", key="n", unit_id="dataset-1")
    with pytest.raises(ValidationError):
        QuantityRef(analysis_id="a", content_hash="hash", key="improvement")


def test_report_cannot_reference_a_missing_claim():
    with pytest.raises(ValidationError):
        ReportContent(title="Report", claims=[{"key": "known", "kind": "hypothesis", "text": "To be tested",
            "basis_keys": ["b1"], "relation": "unverified"}], abstract_claim_keys=["invented"],
            sections=[{"key": "section", "heading": "Method", "claim_keys": ["known"]}], disclosure_keys=[])


def test_live_subscopes_cannot_exceed_campaign_or_reuse_one_judge_family():
    profile = ModelProfile(profile_id="p", account_id="account", base_url="https://model.invalid/v1",
        model="model", credential_env="TEST_MODEL_KEY", model_family="family-a", capability_source="pending",
        pricing=PriceProfile(version="p1", input_microusd_per_million=300000,
            output_microusd_per_million=1200000, source_url="https://model.invalid/pricing", checked_on="2026-10-14"))
    models = {role: profile for role in ("policy", "evidence", "design", "reviewer", "summary", "judge_a", "judge_b")}
    with pytest.raises(ValidationError):
        LiveRunConfig(case_id="case", public_case={}, public_case_sha256="hash", seed_sources=(), models=models)
    models["judge_b"] = profile.model_copy(update={"model_family": "family-b"})
    with pytest.raises(ValidationError):
        LiveRunConfig(case_id="case", public_case={}, public_case_sha256="hash", seed_sources=(), models=models,
            campaign_limit_microusd=100, generation_limit_microusd=90, evaluation_limit_microusd=20)


def test_v6_mode_is_frozen_and_invalid_mode_creates_no_directory(tmp_path):
    root = tmp_path / "invalid"
    with pytest.raises(FrameworkError):
        Workspace.create(root, mode="unknown")
    assert not root.exists()
    live = Workspace.create(tmp_path / "live", mode="live")
    assert Workspace(live.root).identity["mode"] == "live"
    assert live.identity["schema_version"] == "edara.framework-workspace/v6"
