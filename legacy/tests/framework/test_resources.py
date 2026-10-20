"""Shared resource admission is atomic, durable and conservatively accounted."""
from __future__ import annotations

import multiprocessing
import json
import pytest
from offline_guard import install_network_guard

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import AccountLimits, Quote
from edara.framework.storage.resources import ResourceLedger, account_limits_report, release_leaked_slot
from edara.framework.storage.workspace import RunRepository, Workspace, account_row_limits


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def setup_workspace(tmp_path, *, budget=1000, limits=None, clock=None):
    path = tmp_path / "workspace"
    Workspace.create(path)
    workspace = Workspace(path, clock=clock) if clock else Workspace(path)
    workspace.create_campaign("campaign", budget)
    workspace.configure_account("fake", limits or AccountLimits())
    return workspace


def prepare(repo, operation_id, *, bound=60, tokens=10, task=None):
    ledger = ResourceLedger(repo)
    task = task or repo.root_task()
    ledger.prepare(operation_id, task, {"prompt": operation_id},
                   Quote(cost_bound_microusd=bound, token_bound=tokens))
    return ledger


def settle(ledger, operation_id, cost=20):
    ledger.receive(operation_id, {"content": "synthetic response"}, cost)


def test_campaign_reservation_is_shared_and_unused_amount_is_released(tmp_path):
    workspace = setup_workspace(tmp_path, budget=100)
    first = workspace.create_run("supported", "campaign")
    second = workspace.create_run("supported", "campaign")
    a, b = prepare(first, "a"), prepare(second, "b")
    assert a.claim("a").status == "granted"
    assert b.claim("b").status == "waiting"
    assert a.summary()["held_microusd"] == b.summary()["held_microusd"] == 60
    assert b.rows()[0]["send_count"] == 0

    settle(a, "a")
    assert b.claim("b").status == "granted"
    assert b.summary()["spent_microusd"] == 20
    assert b.summary()["held_microusd"] == 60
    settle(b, "b")
    assert b.summary()["spent_microusd"] == 40
    assert b.summary()["available_microusd"] == 60
    assert b.summary()["actual_paid_cost_microusd"] == 0


def test_unknown_retains_budget_and_account_slot_across_reopen(tmp_path):
    workspace = setup_workspace(tmp_path, budget=100, limits=AccountLimits(concurrent=1))
    first = workspace.create_run("supported", "campaign")
    a = prepare(first, "unknown-call")
    assert a.claim("unknown-call").status == "granted"
    a.unknown("unknown-call", "provider may have received this request")

    reopened = Workspace(workspace.root)
    a = ResourceLedger(RunRepository(reopened, first.run_id))
    assert a.claim("unknown-call").status == "unknown"
    assert a.rows()[0]["send_count"] == 1
    assert a.summary()["held_microusd"] == 60
    assert a.summary()["spent_microusd"] == 0
    reopened.create_campaign("other", 1000)
    second = reopened.create_run("supported", "other")
    b = prepare(second, "b")
    assert b.claim("b").status == "waiting"
    assert b.rows()[0]["send_count"] == 0
    assert b.summary()["held_microusd"] == 0


def test_confirmed_not_sent_releases_reservation_and_slot(tmp_path):
    workspace = setup_workspace(tmp_path, budget=60, limits=AccountLimits(concurrent=1))
    first = workspace.create_run("supported", "campaign")
    second = workspace.create_run("supported", "campaign")
    a, b = prepare(first, "a"), prepare(second, "b")
    assert a.claim("a").status == "granted"
    a.not_sent("a", "transport rejected before any send")
    a.not_sent("a", "transport rejected before any send")
    assert a.summary()["held_microusd"] == 0
    assert a.summary()["spent_microusd"] == 0
    assert b.claim("b").status == "granted"


@pytest.mark.parametrize("classification", ("unknown", "not_sent"))
def test_recovery_keeps_the_original_attempt_failure_diagnostic(tmp_path, classification):
    workspace = setup_workspace(tmp_path)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "failed-attempt")
    assert ledger.claim("failed-attempt").status == "granted"
    original = "Original transport failure with its concrete provider detail."
    getattr(ledger, classification)("failed-attempt", original)
    before = ledger.rows()
    amounts = ledger.summary()

    recovered = ResourceLedger(RunRepository(Workspace(workspace.root), repo.run_id))
    getattr(recovered, classification)("failed-attempt", "Generic recovery reclassification.")
    assert recovered.rows() == before
    assert recovered.summary() == amounts
    with workspace.connection() as db:
        attempts = db.execute("SELECT diagnostic FROM attempts WHERE operation_id=? ORDER BY number",
                              ("failed-attempt",)).fetchall()
    assert [row[0] for row in attempts] == [original]


def test_settlement_is_idempotent_and_records_malformed_response_cost(tmp_path):
    workspace = setup_workspace(tmp_path)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "bad-json")
    assert ledger.claim("bad-json").status == "granted"
    response = {"content": "this is not a valid DecisionDraft"}
    ledger.receive("bad-json", response, 23)
    ledger.receive("bad-json", response, 23)
    assert ledger.summary()["spent_microusd"] == 23
    assert ledger.summary()["held_microusd"] == 0
    assert ledger.rows()[0]["response"] == response
    assert ledger.rows()[0]["send_count"] == 1
    for altered_response, altered_cost in ((response, 24), ({"content": "replacement"}, 23)):
        with pytest.raises(FrameworkError):
            ledger.receive("bad-json", altered_response, altered_cost)
    assert ledger.summary()["spent_microusd"] == 23
    assert ledger.rows()[0]["response"] == response


def test_missing_usage_holds_money_without_recording_zero_cost(tmp_path):
    workspace = setup_workspace(tmp_path, limits=AccountLimits(concurrent=1))
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "missing-usage")
    assert ledger.claim("missing-usage").status == "granted"
    ledger.receive("missing-usage", {"content": "response arrived"}, None)
    assert ledger.summary()["held_microusd"] == 60
    assert ledger.rows()[0]["cost_microusd"] is None
    assert ledger.rows()[0]["response"] == {"content": "response arrived"}
    # The reply establishes request completion, so another call can use the slot.
    prepare(repo, "next")
    assert ledger.claim("next").status == "granted"


def test_real_synthetic_overrun_is_preserved_and_blocks_new_sends(tmp_path):
    workspace = setup_workspace(tmp_path)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "overrun", bound=60)
    assert ledger.claim("overrun").status == "granted"
    settle(ledger, "overrun", 75)
    assert ledger.summary()["spent_microusd"] == 75
    assert ledger.summary()["blocked"]
    assert ledger.rows()[0]["cost_microusd"] == 75
    prepare(repo, "next")
    assert ledger.claim("next").status == "waiting"
    assert ledger.rows()[1]["send_count"] == 0


def test_account_slots_are_shared_between_campaigns_but_not_accounts(tmp_path):
    workspace = setup_workspace(tmp_path, limits=AccountLimits(concurrent=1))
    workspace.create_campaign("other", 1000)
    workspace.configure_account("separate", AccountLimits(concurrent=1))
    first = workspace.create_run("supported", "campaign")
    second = workspace.create_run("supported", "other")
    third = workspace.create_run("supported", "other", account_id="separate")
    a, b, c = prepare(first, "a"), prepare(second, "b"), prepare(third, "c")
    assert a.claim("a").status == "granted"
    assert b.claim("b").status == "waiting"
    assert b.summary()["held_microusd"] == 0
    assert c.claim("c").status == "granted"
    settle(a, "a")
    assert b.claim("b").status == "granted"
    assert a.summary()["spent_microusd"] == 20
    assert b.summary()["spent_microusd"] == 0


def test_group_has_its_own_slot_and_window_without_consuming_other_groups(tmp_path):
    clock = Clock()
    workspace = setup_workspace(tmp_path, limits=AccountLimits(concurrent=2), clock=clock)
    workspace.configure_account("fake", AccountLimits(concurrent=1, requests_per_minute=2),
                                rate_group="slow")
    first = workspace.create_run("supported", "campaign", rate_group="slow")
    second = workspace.create_run("supported", "campaign", rate_group="slow")
    default = workspace.create_run("supported", "campaign")
    assert first.root_task().rate_group == second.root_task().rate_group == "slow"
    a, b, c = prepare(first, "slow-a"), prepare(second, "slow-b"), prepare(default, "default")
    assert a.claim("slow-a").status == "granted"
    # Only one request has used the two-request window; this denial is the
    # slow group's occupied slot, not the account's second available slot.
    assert b.claim("slow-b").status == "waiting"
    assert b.rows()[0]["send_count"] == b.rows()[0]["reserved_microusd"] == 0
    assert c.claim("default").status == "granted"
    settle(a, "slow-a")
    assert b.claim("slow-b").status == "granted"
    settle(b, "slow-b")

    third = workspace.create_run("supported", "campaign", rate_group="slow")
    d = prepare(third, "slow-c")
    assert d.claim("slow-c").status == "waiting"
    assert d.rows()[0]["send_count"] == d.rows()[0]["reserved_microusd"] == 0
    clock.now += 60.01
    assert d.claim("slow-c").status == "granted"
    assert c.rows()[0]["slot_active"]


def test_distinct_groups_still_share_the_account_total_limit(tmp_path):
    workspace = setup_workspace(tmp_path, limits=AccountLimits(concurrent=1))
    for group in ("slow", "fast"):
        workspace.configure_account("fake", AccountLimits(concurrent=1), rate_group=group)
    first = workspace.create_run("supported", "campaign", rate_group="slow")
    second = workspace.create_run("supported", "campaign", rate_group="fast")
    a, b = prepare(first, "slow"), prepare(second, "fast")
    assert first.root_task().rate_group == "slow"
    assert second.root_task().rate_group == "fast"
    assert a.claim("slow").status == "granted"
    assert b.claim("fast").status == "waiting"
    assert b.rows()[0]["send_count"] == b.rows()[0]["reserved_microusd"] == 0
    settle(a, "slow")
    assert b.claim("fast").status == "granted"
    with pytest.raises(FrameworkError):
        workspace.create_run("supported", "campaign", rate_group="*")


@pytest.mark.parametrize("limits,advance", (
    (AccountLimits(requests_per_second=1), 1.01),
    (AccountLimits(requests_per_minute=1), 60.01),
    (AccountLimits(tokens_per_minute=15), 60.01),
))
def test_rate_limits_survive_settlement_and_wait_without_reserving(tmp_path, limits, advance):
    clock = Clock()
    workspace = setup_workspace(tmp_path, limits=limits, clock=clock)
    first = workspace.create_run("supported", "campaign")
    workspace.create_campaign("other", 1000)
    second = workspace.create_run("supported", "other")
    a, b = prepare(first, "a"), prepare(second, "b")
    assert a.claim("a").status == "granted"
    settle(a, "a")
    assert b.claim("b").status == "waiting"
    assert b.summary()["held_microusd"] == 0
    assert b.rows()[0]["send_count"] == 0
    clock.now += advance
    assert b.claim("b").status == "granted"
    assert b.rows()[0]["operation_id"] == "b"
    assert b.rows()[0]["send_count"] == 1


def test_run_scope_and_campaign_remain_cumulative_across_new_runs(tmp_path):
    workspace = setup_workspace(tmp_path, budget=100)
    first = workspace.create_run("supported", "campaign", scope_limit=50)
    a = prepare(first, "too-large")
    assert a.claim("too-large").status == "waiting"
    assert a.summary()["held_microusd"] == 0
    prepare(first, "fits", bound=40)
    assert a.claim("fits").status == "granted"
    settle(a, "fits", 40)
    prepare(first, "scope-exhausted", bound=20)
    assert a.claim("scope-exhausted").status == "waiting"
    second = workspace.create_run("supported", "campaign")
    b = prepare(second, "remaining-campaign", bound=60)
    assert b.claim("remaining-campaign").status == "granted"
    settle(b, "remaining-campaign", 60)
    third = workspace.create_run("supported", "campaign")
    c = prepare(third, "new-run-cannot-reset", bound=1)
    assert c.claim("new-run-cannot-reset").status == "waiting"
    assert c.summary()["spent_microusd"] == 100
    assert c.summary()["available_microusd"] == 0


def test_prepared_identity_binds_request_quote_and_authorization(tmp_path):
    workspace = setup_workspace(tmp_path)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "stable")
    task = repo.root_task()
    ledger.prepare("stable", task, {"prompt": "stable"}, Quote(token_bound=10))
    for request, quote, authorization in (
        ({"prompt": "altered"}, Quote(token_bound=10), task),
        ({"prompt": "stable"}, Quote(cost_bound_microusd=1, token_bound=10), task),
        ({"prompt": "stable"}, Quote(token_bound=10), task.model_copy(update={"goal": "expanded"})),
    ):
        with pytest.raises(FrameworkError):
            ledger.prepare("stable", authorization, request, quote)
    assert ledger.rows()[0]["send_count"] == 0
    assert ledger.summary()["held_microusd"] == 0


def test_pause_blocks_new_claim_but_allows_received_call_to_settle(tmp_path):
    workspace = setup_workspace(tmp_path)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "in-flight")
    assert ledger.claim("in-flight").status == "granted"
    prepare(repo, "next")
    repo.pause()
    settle(ledger, "in-flight")
    assert ledger.summary()["spent_microusd"] == 20
    assert ledger.summary()["held_microusd"] == 0
    assert ledger.claim("next").status == "waiting"
    assert ledger.rows()[1]["send_count"] == 0
    repo.pause(False)
    assert ledger.claim("next").status == "granted"


def _claim_child(path, run_id, operation_id, barrier, pipe):
    install_network_guard()
    try:
        ledger = ResourceLedger(RunRepository(Workspace(path), run_id))
        barrier.wait(timeout=30)
        pipe.send(ledger.claim(operation_id).status)
    except BaseException as error:
        pipe.send({"error": repr(error)})
        raise
    finally:
        pipe.close()


@pytest.mark.parametrize("same_operation", (True, False))
def test_two_real_processes_cannot_overspend_or_duplicate_send(tmp_path, same_operation):
    workspace = setup_workspace(tmp_path, budget=100)
    repo = workspace.create_run("supported", "campaign")
    ledger = prepare(repo, "one-send")
    other = repo if same_operation else workspace.create_run("supported", "campaign")
    other_operation = "one-send" if same_operation else "other-send"
    other_ledger = ledger if same_operation else prepare(other, other_operation)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(3)
    pipes = [context.Pipe(duplex=False) for _ in range(2)]
    identities = ((repo.run_id, "one-send"), (other.run_id, other_operation))
    processes = [context.Process(target=_claim_child,
        args=(workspace.root, run_id, operation_id, barrier, writer))
        for (run_id, operation_id), (_, writer) in zip(identities, pipes)]
    try:
        for process in processes:
            process.start()
        barrier.wait(timeout=30)
        statuses = []
        for reader, _ in pipes:
            assert reader.poll(30), "resource claimant failed to return"
            statuses.append(reader.recv())
        for process in processes:
            process.join(30)
            assert process.exitcode == 0
        assert statuses.count("granted") == 1, statuses
        rows = ledger.rows() if same_operation else [*ledger.rows(), *other_ledger.rows()]
        assert sum(row["send_count"] for row in rows) == 1
        assert ledger.summary()["held_microusd"] == 60
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
            process.join(5)
        for reader, writer in pipes:
            reader.close()
            writer.close()


def test_account_row_limits_exclude_the_local_cooldown_policy(tmp_path):
    workspace = setup_workspace(tmp_path)
    with workspace.connection() as db:
        stored = db.execute("SELECT limits FROM accounts WHERE account_id='fake' AND rate_group='*'").fetchone()[0]
    assert "cooldown_seconds" not in json.loads(stored)
    assert stored == account_row_limits(AccountLimits())
    # A different local cooldown changes admission policy, not the stored window limits.
    workspace.configure_account("fake", AccountLimits(cooldown_seconds=5))
    with workspace.connection() as db:
        after = db.execute("SELECT limits FROM accounts WHERE account_id='fake' AND rate_group='*'").fetchone()[0]
    assert after == stored
    with pytest.raises(FrameworkError) as conflict:
        workspace.configure_account("fake", AccountLimits(concurrent=3))
    assert conflict.value.code == "identity_conflict"
    with workspace.connection() as db:
        assert db.execute("SELECT limits FROM accounts WHERE account_id='fake' AND rate_group='*'").fetchone()[0] == stored


def test_released_leaked_slot_frees_the_account_without_resending_the_unknown_call(tmp_path):
    workspace = setup_workspace(tmp_path, limits=AccountLimits(concurrent=1))
    first = workspace.create_run("supported", "campaign")
    second = workspace.create_run("supported", "campaign")
    a, b = prepare(first, "leaked"), prepare(second, "b")
    assert a.claim("leaked").status == "granted"
    a.unknown("leaked", "transport outcome unavailable")
    assert b.claim("b").status == "waiting"
    assert {"operation_id": "leaked", "run_id": first.run_id, "phase": "outcome_unknown",
            "diagnostic": "transport outcome unavailable"} in account_limits_report(workspace)["leaked_slots"]
    with pytest.raises(FrameworkError) as wrong_account:
        release_leaked_slot(workspace, account_id="separate", operation_id="leaked", reason="x")
    assert wrong_account.value.code == "identity_conflict"
    with pytest.raises(FrameworkError) as wrong_phase:
        release_leaked_slot(workspace, account_id="fake", operation_id="b", reason="x")
    assert wrong_phase.value.code == "not_leaked"
    fact = release_leaked_slot(workspace, account_id="fake", operation_id="leaked",
                               reason="operator confirmed the original sender stopped")
    assert (fact["phase_before"], fact["slot_active_after"], fact["send_count"]) == ("outcome_unknown", 0, 1)
    assert b.claim("b").status == "granted"
    # The released operation keeps its money hold, its unknown phase and its single send.
    assert a.claim("leaked").status == "unknown"
    assert a.rows()[0]["send_count"] == 1
    # The campaign keeps that reservation and now also holds the operation whose
    # admission was previously blocked by the leaked slot.
    assert a.summary()["held_microusd"] == 120
