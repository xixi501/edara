"""Recorded service cooling does not retry requests or rewrite their resource facts."""
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import Quote
from edara.framework.storage import cooldowns
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace, dump


NOW = datetime(2026, 10, 15, tzinfo=timezone.utc).timestamp()


def response(headers=None, status=429, **http_fields):
    return {"raw_http": [{"status_code": status, "headers": headers if headers is not None else {},
                         "body_base64": "bm8gc2NpZW50aWZpYyBjb250ZW50", **http_fields}],
            "payload": {"diagnostic": "http_status_" + str(status)}, "simulation_cost_microusd": 20}


@pytest.mark.parametrize("headers,delay,basis", [
    ({"Retry-After": "120"}, 120, "retry_after_seconds"),
    ({"retry-after": "0"}, 0, "retry_after_seconds"),
    ({"retry-after": "Thu, 15 Oct 2026 00:02:00 GMT"}, 120, "retry_after_date"),
    ({"retry-after": "Wed, 14 Oct 2026 23:59:00 GMT"}, 0, "retry_after_date"),
    ({"retry-after": "Thursday, 15-Oct-26 00:02:00 GMT"}, 120, "retry_after_date"),
    ({"retry-after": "Thu Oct 15 00:02:00 2026"}, 120, "retry_after_date"),
    ({}, 300, "fallback_missing"),
    ({"retry-after": "-1"}, 300, "fallback_invalid"),
    ({"retry-after": "1.5"}, 300, "fallback_invalid"),
    ({"retry-after": "tomorrow"}, 300, "fallback_invalid"),
    ({"retry-after": None}, 300, "fallback_invalid"),
    ({"retry-after": ["10", "20"]}, 300, "fallback_invalid"),
    ({"retry-after": "10", "Retry-After": "20"}, 300, "fallback_invalid"),
    ({"retry-after": "Thu, 15 Oct 2026 00:02:00 GMT, 900"}, 300, "fallback_invalid"),
    ({"retry-after": "9" * 5000}, 300, "fallback_invalid"),
])
def test_retry_after_and_explicit_local_fallback(headers, delay, basis):
    raw = response(headers)
    original = deepcopy(raw)
    observed = cooldowns.inspect_response(raw, NOW, 300)
    assert raw == original
    assert observed["until"] == NOW + delay and observed["observed_at"] == NOW
    assert observed["basis"] == basis and observed["rule_version"] == cooldowns.RULE_VERSION


def test_malformed_remote_fields_do_not_prevent_capture_and_unknown_is_not_429():
    assert cooldowns.inspect_response({"raw_http": "malformed"}, NOW, 300) is None
    assert cooldowns.inspect_response({"raw_http": [None, {"status_code": "429"}]}, NOW, 300) is None
    assert cooldowns.inspect_response({"diagnostic": "RemoteProtocolError"}, NOW, 300) is None
    assert cooldowns.inspect_response(response(status=200), NOW, 300) is None
    raw = response(body_complete=False)
    raw["raw_http"][0]["headers"] = ["bad header container"]
    assert cooldowns.inspect_response(raw, NOW, 300)["basis"] == "fallback_invalid"
    # Known 429 headers remain useful even if its body was truncated.
    assert cooldowns.inspect_response(raw, NOW, 300)["until"] == NOW + 300


def setup(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    with workspace.connection() as db:
        db.executescript(cooldowns.SQL)
    workspace.configure_account("service")
    for campaign in ("campaign-a", "campaign-b"):
        workspace.create_campaign(campaign, 10000)
    return workspace


def prepare(repo, identity):
    ledger = ResourceLedger(repo)
    ledger.prepare(identity, repo.root_task(), {"provider_mode": "fake", "request": {"provider": "arxiv", "query": identity}},
                   Quote(cost_bound_microusd=60, token_bound=1), kind="search")
    assert ledger.claim(identity).status == "granted"
    return ledger


def captured(repo, identity, raw, now):
    prepare(repo, identity)
    ref = repo.blobs.put(raw)
    observation = cooldowns.inspect_response(raw, now, 300)
    with repo.workspace.transaction() as db:
        db.execute("UPDATE operations SET response_ref=?,phase='received_unsettled',slot_active=0 WHERE operation_id=?",
                   (dump(ref), identity))
        row = repo._operation(db, identity)
        return cooldowns.record(db, row, dump(ref), observation)


def test_shared_account_uses_longest_deadline_and_replay_never_refreshes(tmp_path):
    workspace = setup(tmp_path)
    first = workspace.create_run("supported", "campaign-a", "service")
    second = workspace.create_run("supported", "campaign-b", "service")
    raw = response({"retry-after": "600"})
    fact = captured(first, "long", raw, NOW)
    captured(second, "short", response({"retry-after": "10"}), NOW + 5)
    before = ResourceLedger(first).row("long")
    with workspace.transaction() as db:
        assert cooldowns.active(db, "service", NOW + 20) == fact
        assert cooldowns.active(db, "another-service", NOW) is None
        original = first._operation(db, "long")
        replay = cooldowns.record(db, original, original["response_ref"], cooldowns.inspect_response(raw, NOW + 10000, 300))
        assert replay == fact
        assert cooldowns.active(db, "service", NOW + 600) is None
        assert cooldowns.active(db, "service", NOW - 1) == fact  # A backward clock cannot expire it.
    assert ResourceLedger(first).row("long") == before


def test_cooldown_requires_exact_captured_response_and_capture_transaction(tmp_path):
    workspace = setup(tmp_path)
    repo = workspace.create_run("supported", "campaign-a", "service")
    raw = response()
    prepare(repo, "uncaptured")
    ref = repo.blobs.put(raw)
    observation = cooldowns.inspect_response(raw, NOW, 300)
    with workspace.transaction() as db:
        with pytest.raises(FrameworkError) as absent:
            cooldowns.record(db, repo._operation(db, "uncaptured"), ref, observation)
        assert absent.value.code == "unbound_response"
    ResourceLedger(repo).capture("uncaptured", raw)
    with workspace.connection() as db:
        with pytest.raises(FrameworkError) as no_transaction:
            cooldowns.record(db, repo._operation(db, "uncaptured"), ref, observation)
        assert no_transaction.value.code == "invalid_operation"
    changed = cooldowns.inspect_response(response({"retry-after": "900"}), NOW, 300)
    with workspace.transaction() as db:
        with pytest.raises(FrameworkError) as different_response:
            cooldowns.record(db, repo._operation(db, "uncaptured"), ref, changed)
        assert different_response.value.code == "unbound_response"
        assert db.execute("SELECT COUNT(*) FROM service_cooldowns").fetchone()[0] == 0


def test_cooldown_capture_rolls_back_together_and_never_changes_unknown(tmp_path):
    workspace = setup(tmp_path)
    repo = workspace.create_run("supported", "campaign-a", "service")
    ledger = prepare(repo, "unknown")
    ledger.unknown("unknown", "RemoteProtocolError")
    before = ledger.row("unknown")
    raw, ref = response(), repo.blobs.put(response())
    prepare(repo, "rolled-back")
    with pytest.raises(RuntimeError):
        with workspace.transaction() as db:
            db.execute("UPDATE operations SET response_ref=?,phase='received_unsettled',slot_active=0 WHERE operation_id='rolled-back'", (dump(ref),))
            cooldowns.record(db, repo._operation(db, "rolled-back"), ref, cooldowns.inspect_response(raw, NOW, 300))
            raise RuntimeError("exit before atomic capture commit")
    with workspace.connection() as db:
        assert cooldowns.active(db, "service", NOW) is None
    assert ledger.row("rolled-back")["response"] is None
    assert ledger.row("rolled-back")["slot_active"]
    assert ledger.row("unknown") == before
