"""Pure previews do not fetch data, read credentials or invent relay capacity."""
from copy import deepcopy
import json

from edara.framework.profiles.live import preview, legacy_public_settings, validate_public_case
from edara.framework.storage.science_sources import digest
from test_live_provider import config


def public_case(topic="A public scientific research question"):
    references = [{"reference_id": f"seed-{index}", "title": f"Public inspiration {index}"} for index in range(1, 6)]
    return {"schema_version": "edara.ai-idea-bench-case/v1", "case_id": "public-development-case", "split": "development",
        "setting": "fixed-inspiration-fulltext-selected-proposal", "topic": topic, "references": references,
        "source_boundary": {"allowed_reference_ids": [r["reference_id"] for r in references],
                            "additional_papers_allowed": False, "fulltext_required": True, "target_paper_allowed": False}}


PARSER = {"python": "D:/explicit-parser/python.exe", "resources": "D:/explicit-parser/resources", "resources_sha256": "a"*64}


def test_ready_preview_uses_public_topic_and_explicit_augmented_retrieval_limits():
    public = public_case()
    result = preview(public, config().models, PARSER)
    assert result["status"] == "ready" and result["missing"] == []
    assert result["config"]["public_case_sha256"] == digest(public)
    assert result["config"]["public_case"] == public
    settings = result["settings"]
    assert settings["problem"]["question"] == public["topic"]
    assert len(settings["design_briefs"]) == 2 and settings["design_briefs"][0] != settings["design_briefs"][1]
    assert settings["setting"] == "augmented-development-proposal"
    assert settings["input_case_setting"] == public["setting"]
    assert settings["max_searches"] == 12 and settings["max_sources"] == 15
    assert settings["selector"] == "lexical" and settings["providers"] == ["arxiv", "crossref"]
    assert settings["experiment_status"] == "not_run" and "fixtures" not in settings
    assert "condition C" not in json.dumps(settings)
    assert settings["role_limits"]["reviewer"]["output_token_limit"] == 2048


def test_missing_autodl_endpoint_capacity_and_price_remain_not_ready():
    models = dict(config().models)
    model = models["reviewer"]
    models["reviewer"] = model.model_copy(update={"model": "GLM-5.3-flash", "capability_verified": False,
        "context_window": None, "max_output_tokens": None,
        "pricing": model.pricing.model_copy(update={"verified": False, "currency_basis": "CNY"})})
    result = preview(public_case(), models, PARSER)
    fields = {row["field"] for row in result["missing"]}
    assert result["status"] == "not_ready" and result["settings"] is None
    assert {"models.reviewer.capability_verified", "models.reviewer.context_window",
            "models.reviewer.max_output_tokens", "models.reviewer.pricing.verified",
            "models.reviewer.pricing.currency_basis"} <= fields
    assert result["models"]["reviewer"]["quote_microusd"] is None
    assert result["proposal_outline"]["problem"]["question"] == public_case()["topic"]


def test_private_case_fields_are_rejected_without_echoing_their_values():
    public = {**public_case(), "target_paper": "PRIVATE_TARGET_MUST_NOT_APPEAR"}
    result = preview(public, config().models, PARSER)
    assert result["status"] == "not_ready" and result["config"] is None
    assert "PRIVATE_TARGET_MUST_NOT_APPEAR" not in json.dumps(result)


def test_seed_sources_cannot_import_old_scientific_outcomes_or_replace_references():
    seeds = deepcopy(public_case()["references"])
    seeds[0]["old_review"] = "PRIVATE_OLD_OUTCOME"
    result = preview(public_case(), config().models, PARSER, seed_sources=seeds)
    assert result["status"] == "not_ready" and result["config"] is None
    assert "PRIVATE_OLD_OUTCOME" not in json.dumps(result)


def test_shared_profile_identity_cannot_name_different_prepared_parameters():
    models = dict(config().models)
    models["reviewer"] = models["reviewer"].model_copy(update={"profile_id": "design", "parameters": {"max_tokens": 4096}})
    result = preview(public_case(), models, PARSER)
    assert result["status"] == "not_ready"
    assert any(row["field"].endswith(".profile_id") for row in result["missing"])


def test_legacy_projection_whitelists_nonsecret_fields_without_promoting_old_caps():
    secret = "NEVER_ECHO_THIS_CREDENTIAL_VALUE"
    old = {"api_key": secret, "roles": {"policy": {"api_key": secret, "api_key_env": "EXPLICIT_KEY_REFERENCE",
        "base_url": "https://api.deepseek.com", "headers": {"Authorization": secret},
        "identity": {"model_id": "deepseek-flash", "adapter_id": "old-adapter", "provider_endpoint_id": "official", "secret": secret},
        "parameters": {"max_tokens": 32768, "temperature": 0, "json_mode": True,
                       "request_options": {"reasoning_effort": "low", "api_key": secret,
                                           "thinking": {"type": "enabled", "private_key": secret}}}}},
        "billing_policy": {"pricing": [{"model": "deepseek-flash", "input_microusd_per_million_tokens": 300000,
                                        "output_microusd_per_million_tokens": 1200000, "api_key": secret}]}}
    result = legacy_public_settings(old)
    assert secret not in json.dumps(result)
    assert result["roles"]["policy"]["parameters"]["thinking"] == {"type": "enabled"}
    assert result["roles"]["policy"]["max_output_tokens"] is None
    assert result["roles"]["policy"]["capability_verified"] is False
    assert result["pricing_verified"] is False
    assert result["roles"]["policy"]["credential_env"] == "EXPLICIT_KEY_REFERENCE"


def test_parser_configuration_gap_is_explicit_without_accessing_a_path():
    result = preview(public_case(), config().models, {})
    assert result["status"] == "not_ready"
    assert any(row["field"] == "parser" for row in result["missing"])
