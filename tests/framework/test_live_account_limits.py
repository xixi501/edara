"""Live concurrency and account limits are explicit configuration, not fixed constants."""
from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from edara.framework import cli
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig, ModelProfile, PriceProfile
from edara.framework.domain.workspace import AccountLimits
from edara.framework.runtime.host import parallel_task_limit
from edara.framework.storage.live_repository import (DEFAULT_LITERATURE_ACCOUNT_LIMITS,
    DEFAULT_MODEL_ACCOUNT_LIMITS, configure_live_accounts, missing_account_limits)
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace, account_row_limits, dump

from test_live_ledger import live_run, prepare

ROLES = ("policy", "evidence", "design", "reviewer", "summary", "judge_a", "judge_b")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def model_profiles():
    price = PriceProfile(version="test-price-v1", input_microusd_per_million=1,
        output_microusd_per_million=2, source_url="https://provider.invalid/pricing",
        checked_on="2026-10-14", verified=True)
    return {role: ModelProfile(profile_id=role, account_id="model-account",
        base_url="https://provider.invalid/v1", model="fixture", credential_env="UNUSED_TEST_KEY",
        context_window=65536, max_output_tokens=8192, capability_source="offline fixture",
        capability_verified=True, pricing=price, model_family="a" if role != "judge_b" else "b")
        for role in ROLES}


def frozen(**updates):
    values = {"case_id": "case", "public_case": {}, "public_case_sha256": "hash", "seed_sources": (),
        "models": model_profiles(), "campaign_limit_microusd": 100, "generation_limit_microusd": 80,
        "evaluation_limit_microusd": 20}
    values.update(updates)
    return LiveRunConfig(**values)


def explicit_limits(cooldown=60, concurrent=3):
    """Every account of the default retrieval policy, with the literature values of today."""
    return {"model-account": {"concurrent": concurrent, "requests_per_second": 5,
                "requests_per_minute": 120, "tokens_per_minute": 1_000_000, "cooldown_seconds": cooldown},
        "literature:arxiv": {"concurrent": 1, "requests_per_second": 1, "requests_per_minute": 20,
                             "minimum_interval_seconds": 3},
        "literature:crossref": {"concurrent": 1, "requests_per_second": 1, "requests_per_minute": 60,
                                "minimum_interval_seconds": 1},
        "literature:pdf": {"concurrent": 1, "requests_per_second": 1, "requests_per_minute": 20,
                           "minimum_interval_seconds": 3}}


def store_config(repo, config):
    with repo.workspace.transaction() as db:
        db.execute("UPDATE live_configs SET data=? WHERE run_id=?", (dump(config), repo.run_id))


def test_frozen_configuration_without_the_new_keys_keeps_today_defaults(tmp_path):
    repo = live_run(tmp_path)
    stored = repo.live_config().model_dump(mode="json")
    del stored["account_limits"]
    del stored["max_parallel_tasks"]
    config = LiveRunConfig.model_validate(stored)
    assert config.account_limits == {} and config.max_parallel_tasks == 2
    assert AccountLimits().cooldown_seconds == 60
    store_config(repo, config)
    assert parallel_task_limit(repo) == 2


def test_account_limits_are_bounded_by_pydantic():
    for bad in ({"concurrent": 0}, {"requests_per_second": 0}, {"cooldown_seconds": 0},
                {"cooldown_seconds": 90_000}):
        with pytest.raises(ValidationError):
            frozen(account_limits={"model-account": bad})
    for bad in (0, 9):
        with pytest.raises(ValidationError):
            frozen(max_parallel_tasks=bad)


def test_explicit_limits_must_cover_every_model_and_literature_account():
    assert missing_account_limits(frozen()) == []
    assert missing_account_limits(frozen(account_limits=explicit_limits())) == []
    partial = frozen(account_limits={"model-account": {"concurrent": 2}})
    assert [row["field"] for row in missing_account_limits(partial)] == [
        "account_limits.literature:arxiv", "account_limits.literature:crossref",
        "account_limits.literature:pdf"]


def test_configured_limits_reach_account_rows_while_legacy_defaults_stay_byte_identical(tmp_path):
    configured = Workspace.create(tmp_path / "configured", mode="live")
    configured.create_campaign("campaign", 100)
    configure_live_accounts(configured, frozen(account_limits=explicit_limits()))
    with configured.connection() as db:
        rows = {tuple(row[:2]): json.loads(row[2])
                for row in db.execute("SELECT account_id,rate_group,limits FROM accounts")}
    assert rows[("model-account", "*")]["concurrent"] == 3
    assert rows[("model-account", "default")]["requests_per_minute"] == 120
    assert rows[("literature:arxiv", "default")]["requests_per_minute"] == 20
    # The local cooldown policy configures admission; it is not an account row field.
    assert "cooldown_seconds" not in rows[("model-account", "default")]
    with pytest.raises(FrameworkError) as conflict:
        configure_live_accounts(configured, frozen(account_limits=explicit_limits(concurrent=4)))
    assert conflict.value.code == "identity_conflict"

    # An empty entry writes today's constants, so a row written before this
    # change keeps its exact bytes and re-configuring it is not a conflict.
    historical = Workspace.create(tmp_path / "historical", mode="live")
    historical.create_campaign("campaign", 100)
    legacy_row = dump({"concurrent": 2, "requests_per_second": 2, "requests_per_minute": 60,
        "tokens_per_minute": 4_194_304, "minimum_interval_seconds": 0.0})
    with historical.transaction() as db:
        db.execute("INSERT INTO accounts VALUES (?,?,?)", ("model-account", "*", legacy_row))
    configure_live_accounts(historical, frozen())
    configure_live_accounts(historical, frozen())
    with historical.connection() as db:
        stored = {tuple(row[:2]): row[2]
                  for row in db.execute("SELECT account_id,rate_group,limits FROM accounts")}
    assert stored[("model-account", "*")] == legacy_row   # the pre-existing row is not rewritten
    assert stored[("model-account", "default")] == legacy_row
    assert account_row_limits(DEFAULT_MODEL_ACCOUNT_LIMITS) == legacy_row


@pytest.mark.parametrize("status", (429, 503))
def test_recorded_provider_throttle_cools_only_its_account_and_never_resends(tmp_path, status):
    repo = live_run(tmp_path)
    clock = Clock()
    repo.workspace.clock = clock
    ledger = prepare(repo, "throttled", bound=0)
    assert ledger.claim("throttled").status == "granted"
    assert ledger.row("throttled")["slot_active"] is True
    ledger.capture_raw("throttled", {"status_code": status, "headers": {}, "body_base64": ""})

    with repo.workspace.connection() as db:
        until = db.execute("SELECT until FROM service_cooldowns WHERE operation_id='throttled'").fetchone()[0]
    assert until == 1060.0
    assert ResourceLedger(repo).summary()["provider_cooldowns"] == [
        {"account_id": "model-account", "retry_at": 1060.0}]
    waiting = prepare(repo, "after-throttle", bound=0).claim("after-throttle")
    assert (waiting.status, waiting.retry_at) == ("waiting", 1060.0)
    assert ResourceLedger(repo).row("after-throttle")["send_count"] == 0
    clock.now = 1060.01
    assert prepare(repo, "after-throttle", bound=0).claim("after-throttle").status == "granted"
    # The throttled dispatch itself stays a saved response and is never resent.
    assert ledger.claim("throttled").status == "received"
    assert ledger.row("throttled")["send_count"] == 1


def test_healthy_response_records_no_cooldown_and_a_configured_duration_is_used(tmp_path):
    repo = live_run(tmp_path)
    repo.workspace.clock = Clock()
    ledger = prepare(repo, "healthy", bound=0)
    assert ledger.claim("healthy").status == "granted"
    ledger.capture_raw("healthy", {"status_code": 200, "headers": {}, "body_base64": ""})
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM service_cooldowns").fetchone()[0] == 0
    assert prepare(repo, "next", bound=0).claim("next").status == "granted"

    custom = live_run(tmp_path / "custom")
    custom.workspace.clock = Clock()
    store_config(custom, frozen(account_limits=explicit_limits(cooldown=5)))
    throttled = prepare(custom, "throttled", bound=0)
    assert throttled.claim("throttled").status == "granted"
    throttled.capture_raw("throttled", {"status_code": 503, "headers": {}, "body_base64": ""})
    cooling = prepare(custom, "after", bound=0).claim("after")
    assert (cooling.status, cooling.retry_at) == ("waiting", 1005.0)


def test_host_parallel_limit_follows_the_frozen_run_configuration(tmp_path):
    repo = live_run(tmp_path)
    assert parallel_task_limit(repo) == 2
    store_config(repo, frozen(max_parallel_tasks=5))
    assert parallel_task_limit(repo) == 5
    simulation = Workspace.create(tmp_path / "simulation")
    simulation.create_campaign("campaign", 1000)
    simulation.configure_account("fake")
    assert parallel_task_limit(simulation.create_run("supported", "campaign")) == 2


def test_account_limits_show_reports_limits_held_slots_and_differences_without_writing(tmp_path, capsys):
    repo = live_run(tmp_path)
    ledger = ResourceLedger(repo)
    prepare(repo, "leaked", bound=0)
    assert ledger.claim("leaked").status == "granted"
    ledger.unknown("leaked", "provider may have received this request")
    for provider, limits in DEFAULT_LITERATURE_ACCOUNT_LIMITS.items():
        repo.workspace.configure_account("literature:" + provider, limits)
    store_config(repo, frozen(account_limits=explicit_limits()))
    workspace = str(repo.workspace.root)

    assert cli.main(["account-limits", "--workspace", workspace]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["leaked_slots"] == [{"operation_id": "leaked", "run_id": repo.run_id,
        "phase": "outcome_unknown", "diagnostic": "provider may have received this request"}]
    assert {("model-account", "*"), ("model-account", "default"),
            ("literature:pdf", "default")} <= {(row["account_id"], row["rate_group"])
                                               for row in shown["accounts"]}
    differences = {row["account_id"]: row for row in shown["configured_differences"]}
    assert set(differences) == {"model-account"}
    assert differences["model-account"]["configured"]["concurrent"] == 3
    assert differences["model-account"]["configured"]["cooldown_seconds"] == 60
    assert differences["model-account"]["stored"]["concurrent"] == 2
    assert cli.main(["account-limits", "--workspace", workspace, "--show"]) == 0
    assert json.loads(capsys.readouterr().out) == shown
    with repo.workspace.connection() as db:
        stored = db.execute("SELECT limits FROM accounts WHERE account_id='model-account' "
                            "AND rate_group='*'").fetchone()[0]
    assert json.loads(stored)["concurrent"] == 2  # a difference is reported, never reconciled
    assert cli.main(["account-limits", "--workspace", workspace, "--account", "model-account"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


def test_release_leaked_slot_requires_an_unknown_held_slot_and_records_one_immutable_fact(tmp_path, capsys):
    repo = live_run(tmp_path)
    ledger = ResourceLedger(repo)
    prepare(repo, "inflight", bound=0)
    assert ledger.claim("inflight").status == "granted"
    prepare(repo, "leaked", bound=60)
    assert ledger.claim("leaked").status == "granted"
    ledger.unknown("leaked", "provider may have received this request")
    prepare(repo, "blocked", bound=0)
    assert ledger.claim("blocked").status == "waiting"

    workspace = str(repo.workspace.root)
    for arguments, code, exit_code in (
            (["--account", "literature:arxiv", "--operation-id", "leaked", "--reason", "x"],
             "identity_conflict", 1),
            (["--account", "model-account", "--operation-id", "inflight", "--reason", "x"], "not_leaked", 1),
            (["--account", "model-account", "--operation-id", "missing", "--reason", "x"],
             "invalid_operation", 1),
            (["--account", "model-account", "--operation-id", "leaked"], "invalid_arguments", 2)):
        assert cli.main(["account-limits", "--workspace", workspace, "--release-leaked",
                         *arguments]) == exit_code
        assert json.loads(capsys.readouterr().err)["error"]["code"] == code
    assert cli.main(["account-limits", "--workspace", workspace, "--release-leaked", "--show",
                     "--account", "model-account", "--operation-id", "leaked", "--reason", "x"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"

    assert cli.main(["account-limits", "--workspace", workspace, "--release-leaked",
                     "--account", "model-account", "--operation-id", "leaked",
                     "--reason", "confirmed provider-side completion"]) == 0
    fact = json.loads(capsys.readouterr().out)
    assert (fact["phase_before"], fact["slot_active_before"], fact["slot_active_after"]) == (
        "outcome_unknown", 1, 0)
    assert fact["released_at"] > 0 and fact["reserved_microusd"] == 60
    assert fact["reason"] == "confirmed provider-side completion"
    with repo.workspace.connection() as db:
        stored = db.execute("SELECT released_at, reason, data FROM account_slot_releases "
                            "WHERE operation_id=?", ("leaked",)).fetchone()
    assert stored["released_at"] == fact["released_at"] and stored["reason"] == fact["reason"]
    assert json.loads(stored["data"]) == fact
    released = ResourceLedger(repo).row("leaked")
    assert released["slot_active"] is False and released["phase"] == "outcome_unknown"
    assert released["send_count"] == 1 and released["reserved_microusd"] == 60
    assert ResourceLedger(repo).summary()["held_microusd"] == 60  # the money hold stays conservative
    assert ResourceLedger(repo).claim("leaked").status == "unknown"  # no resend is ever created
    assert ResourceLedger(repo).claim("blocked").status == "granted"  # the freed slot is now usable
    assert cli.main(["account-limits", "--workspace", workspace, "--release-leaked",
                     "--account", "model-account", "--operation-id", "leaked", "--reason", "twice"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "not_leaked"
    with repo.workspace.connection() as db:
        facts = db.execute("SELECT data FROM account_slot_releases WHERE operation_id='leaked'").fetchall()
    assert len(facts) == 1
    assert json.loads(facts[0][0])["reason"] == "confirmed provider-side completion"
