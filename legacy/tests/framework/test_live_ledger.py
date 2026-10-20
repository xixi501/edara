"""Live raw response facts and fees survive independently of message parsing."""
import base64
import hashlib
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig, ModelProfile, PriceProfile, PreparedModelCall, Metering
from edara.framework.domain.workspace import Quote
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace, dump


def live_run(tmp_path):
    workspace = Workspace.create(tmp_path / "live", mode="live")
    workspace.create_campaign("campaign", 100)
    workspace.configure_account("model-account")
    repo = workspace.create_run("supported", "campaign", "model-account")
    price = PriceProfile(version="test-price-v1", input_microusd_per_million=1,
        output_microusd_per_million=2, source_url="https://provider.invalid/pricing",
        checked_on="2026-10-14", verified=True)
    profiles = {role: ModelProfile(profile_id=role, account_id="model-account",
        base_url="https://provider.invalid/v1", model="fixture", credential_env="UNUSED_TEST_KEY",
        context_window=65536, max_output_tokens=8192, capability_source="offline fixture",
        capability_verified=True, pricing=price, model_family="a" if role != "judge_b" else "b")
        for role in ("policy", "evidence", "design", "reviewer", "summary", "judge_a", "judge_b")}
    config = LiveRunConfig(case_id="test", public_case={}, public_case_sha256="hash", seed_sources=(), models=profiles,
        campaign_limit_microusd=100, generation_limit_microusd=80, evaluation_limit_microusd=20)
    with workspace.transaction() as db:
        db.execute("INSERT INTO live_configs VALUES (?,?)", (repo.run_id, dump(config)))
    return repo


def prepare(repo, identity="call", *, mode="live", bound=60):
    quote = Quote(pricing_version="test-price-v1", mode=mode, cost_bound_microusd=bound, token_bound=3)
    body = {"model": "fixture", "messages": [{"role": "user", "content": identity}], "max_tokens": 1}
    wire = json.dumps(body, sort_keys=True).encode()
    prepared = PreparedModelCall(profile_id="policy", account_id="model-account", rate_group="default",
        endpoint="https://provider.invalid/v1/chat/completions", credential_env="UNUSED_TEST_KEY", body=body,
        wire_base64=base64.b64encode(wire).decode(), quote=quote,
        request_fingerprint=hashlib.sha256(wire).hexdigest(), input_bound=2, output_limit=1,
        token_estimator="fixture")
    request = {"provider_mode": "live", "model_identity": "edara-live:policy:fixture",
        "prepared_call": prepared.model_dump(mode="json")}
    ledger = ResourceLedger(repo)
    ledger.prepare(identity, repo.root_task(), request, quote)
    return ledger


def test_raw_saved_without_parse_is_reused_and_billed_once(tmp_path):
    repo = live_run(tmp_path); ledger = prepare(repo)
    assert ledger.claim("call").status == "granted"
    raw = {"status_code": 200, "body_base64": base64.b64encode(b"not JSON").decode()}
    ledger.capture_raw("call", raw)
    assert ResourceLedger(repo).claim("call").status == "received"
    meter = Metering(status="metered", input_tokens=2, output_tokens=1,
        cost_microusd=20, pricing_version="test-price-v1")
    ledger.settle_raw("call", meter); ledger.settle_raw("call", meter)
    assert ledger.row("call")["raw_response"] == raw
    assert ledger.row("call")["response"] is None
    assert ledger.row("call")["send_count"] == 1
    assert ledger.summary()["spent_microusd"] == 20
    assert ledger.summary()["actual_paid_cost_microusd"] is None
    ledger.capture("call", {"normalized": "message"})
    assert ledger.row("call")["phase"] == "received"


def test_missing_usage_keeps_money_after_slot_is_released(tmp_path):
    ledger = prepare(live_run(tmp_path)); ledger.claim("call")
    ledger.capture_raw("call", {"body_base64": "e30="})
    ledger.settle_raw("call", Metering(status="unknown", pricing_version="test-price-v1", diagnostic="missing usage"))
    row = ledger.row("call")
    assert row["reserved_microusd"] == 60 and row["cost_microusd"] is None
    assert not row["slot_active"]
    with pytest.raises(FrameworkError): ledger.not_sent("call", "response already exists")
    ledger.unknown("call", "controller restart")
    assert ledger.claim("call").status == "received"


def test_live_workspace_refuses_simulation_and_foreign_account(tmp_path):
    repo = live_run(tmp_path)
    with pytest.raises(FrameworkError): prepare(repo, mode="simulation")
    ledger = prepare(repo)
    row = ledger.row("call")
    changed = row["request"]
    changed["prepared_call"]["account_id"] = "foreign"
    with pytest.raises(FrameworkError):
        ledger.prepare("other", repo.root_task(), changed, Quote.model_validate(row["quote"]))
    assert len(ledger.rows()) == 1


def test_real_overrun_is_recorded_and_blocks_new_send(tmp_path):
    repo = live_run(tmp_path); ledger = prepare(repo); ledger.claim("call")
    ledger.capture_raw("call", {"body_base64": "e30="})
    ledger.settle_raw("call", Metering(status="metered", input_tokens=2, output_tokens=1,
        cost_microusd=70, pricing_version="test-price-v1"))
    assert ledger.row("call")["cost_microusd"] == 70
    prepare(repo, "next", bound=10)
    assert ledger.claim("next").status == "waiting"
    assert ledger.summary()["blocked"]


def test_unknown_send_keeps_hold_slot_and_original_identity(tmp_path):
    repo = live_run(tmp_path); ledger = prepare(repo); ledger.claim("call")
    ledger.unknown("call", "crashed before receiving bytes")
    again = prepare(repo)
    assert again.claim("call").status == "unknown"
    assert again.row("call")["send_count"] == 1
    assert again.row("call")["slot_active"]
    assert again.row("call")["reserved_microusd"] == 60
