"""A paid correction is explicit, bounded, replayable and scientifically unchanged."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage import format_repair as format_repair_module
from edara.framework.storage.format_repair import original_request
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
from test_live_execution import install_sender, invoke, live_workspace


ORIGINAL = {"action": "STOP", "reason": "Insufficient evidence", "targets": []}
FIXED = {"action": "stop", "reason": "Insufficient evidence"}


def repair(calls, identity="original", response=None, messages=None, tools=None, output_limit=2048, parameters=None):
    model = calls.repository.live_config().models["policy"]
    return asyncio.run(calls.repair_format(identity, calls.repository.root_task(),
        messages or [HumanMessage(content="The explicit public research question")], tools or [],
        response or AIMessage(content="Caller data must not override the saved response"),
        FrameworkError("invalid_model_output", "Expected a lower-case action"),
        model_identity=f"edara-live:{model.profile_id}:{model.model}", output_limit=output_limit, parameters=parameters or {}))


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_settlement"])
def test_single_format_repair_keeps_original_cost_and_replays_without_send(tmp_path, monkeypatch, boundary):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    original = invoke(calls, "original")
    clock.advance()
    if boundary:
        def crash(at, identity):
            if at == boundary and identity.endswith("/format-repair"):
                raise RuntimeError("exit before returning correction")
        calls.fault = crash
        with pytest.raises(RuntimeError):
            repair(calls, response=original)
    else:
        fixed, identity = repair(calls, response=original)
        assert json.loads(fixed.content) == FIXED and identity == "original/format-repair"
    reopened = AsyncCalls(ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id))
    fixed, identity = repair(reopened, response=AIMessage(content='{"action":"dispatch"}'))
    assert json.loads(fixed.content) == FIXED
    assert identity == "original/format-repair" and len(sent) == 2
    assert reopened.ledger.summary()["spent_microusd"] == 320
    assert [r["send_count"] for r in reopened.rows()] == [1, 1]
    assert all(r["reserved_microusd"] == 0 for r in reopened.rows())
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 1
    # A second original response in the same task cannot acquire another correction.
    clock.advance()
    sent_more = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10))
    invoke(reopened, "next-original")
    with pytest.raises(FrameworkError) as exhausted:
        repair(reopened, "next-original")
    assert exhausted.value.code == "format_repair_exhausted" and len(sent_more) == 1


def test_format_repair_retries_until_content_preserving_correction(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3)
    changed = {"action": "dispatch", "reason": "Insufficient evidence"}
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10),
        (json.dumps(changed), "stop", 20), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    fixed, identity = repair(calls)
    assert json.loads(fixed.content) == FIXED
    assert identity == "original/format-repair-2"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        saved = calls.ledger.row("original/format-repair-2")["request"]
        assert original_request(repo, db, "original/format-repair-2", saved)["messages"] == calls.ledger.row("original")["request"]["messages"]


def test_content_preserving_but_schema_invalid_repair_is_not_accepted(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=2)
    invalid = {"action": "dispatch"}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
        (json.dumps(invalid), "stop", 20), (json.dumps(invalid), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    with pytest.raises(FrameworkError) as failure:
        repair(calls)
    assert failure.value.code == "invalid_model_output"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        data = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])
    assert not any(item.get("code") == "accepted" for item in data["attempts"])


def test_malformed_correction_is_recorded_and_retried_against_complete_original(tmp_path, monkeypatch):
    # Retain the failed not-json input: a bad correction is not a new original.
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=2)
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10),
        ("not-json", "stop", 20), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    fixed, identity = repair(calls)
    assert json.loads(fixed.content) == FIXED
    assert identity == "original/format-repair-2"
    with repo.workspace.connection() as db:
        record = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])
    assert [item["code"] for item in record["attempts"]] == ["invalid_model_output", "accepted"]
    assert calls.ledger.row("original/format-repair")["response"]["data"]["content"] == "not-json"
    assert len(sent) == 3 and calls.ledger.summary()["spent_microusd"] == 500
    before = calls.rows()
    reopened = AsyncCalls(ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id))
    assert repair(reopened)[1] == identity
    assert reopened.rows() == before and len(sent) == 3


def test_second_format_repair_not_sent_resumes_without_duplicate_original(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3)
    changed = {"action": "dispatch", "reason": "Insufficient evidence"}
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10),
        (json.dumps(changed), "stop", 20),
        FrameworkError("not_sent", "connect failed before second correction"),
        (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    with pytest.raises(FrameworkError) as failure:
        repair(calls)
    assert failure.value.code == "not_sent"
    fixed, identity = repair(AsyncCalls(ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)))
    assert json.loads(fixed.content) == FIXED
    assert identity == "original/format-repair-2"
    assert len(sent) == 4


def test_second_format_repair_received_unsettled_resumes_at_saved_position(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3)
    changed = {"action": "dispatch", "reason": "Insufficient evidence"}
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10),
        (json.dumps(changed), "stop", 20), (json.dumps(changed), "stop", 20),
        (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    def crash(at, identity):
        if at == "after_response_saved" and identity.endswith("/format-repair-2"):
            raise RuntimeError("exit after saving second correction")
    calls.fault = crash
    with pytest.raises(RuntimeError):
        repair(calls)
    clock.advance()
    reopened = AsyncCalls(ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id))
    fixed, identity = repair(reopened)
    assert json.loads(fixed.content) == FIXED
    assert identity == "original/format-repair-3"
    assert len(sent) == 4


@pytest.mark.parametrize("changed", [
    {"action": "dispatch", "reason": "Insufficient evidence"},
    {"action": "stop", "reason": "The method has been falsified"},
    {"action": "stop", "reason": "Insufficient evidence", "selected_candidate_id": "new-id"},
])
def test_format_repair_rejects_scientific_changes_but_retains_both_fees(tmp_path, monkeypatch, changed):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=2)
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10),
        *((json.dumps(changed), "stop", 20) for _ in range(2)))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    with pytest.raises(FrameworkError) as failure:
        repair(calls)
    assert failure.value.code in {"scientific_change_in_format_repair", "invalid_model_output"}
    assert len(sent) == 3
    # A restart repeats the rejection, not the paid request.
    with pytest.raises(FrameworkError) as recovered:
        repair(AsyncCalls(ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)))
    assert recovered.value.code in {"scientific_change_in_format_repair", "format_repair_exhausted", "invalid_model_output"} and len(sent) == 3


@pytest.mark.parametrize("case", ["truncated", "unknown", "incomplete_json"])
def test_truncation_unknown_and_incomplete_content_do_not_trigger_a_repair(tmp_path, monkeypatch, case):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    answer = RuntimeError("request dispatched but response lost") if case == "unknown" else (
        '{"action":', "length" if case == "truncated" else "stop", 10)
    sent = install_sender(monkeypatch, answer)
    calls = AsyncCalls(repo)
    if case == "unknown":
        with pytest.raises(RuntimeError): invoke(calls, "original")
    elif case == "truncated":
        with pytest.raises(FrameworkError) as failure: invoke(calls, "original")
        assert failure.value.code == "model_output_truncated"
    else:
        invoke(calls, "original")
    with pytest.raises(FrameworkError):
        repair(calls)
    assert len(sent) == 1 and len(calls.rows()) == 1
    row = calls.ledger.row("original")
    if case == "unknown":
        assert row["phase"] == "outcome_unknown" and row["reserved_microusd"] > 0 and row["slot_active"]
        with pytest.raises(FrameworkError) as recovery: invoke(calls, "original")
        assert recovery.value.code == "outcome_unknown" and len(sent) == 1
    else:
        assert row["cost_microusd"] == 140 and row["reserved_microusd"] == 0


@pytest.mark.parametrize("changed", [
    {"messages": [HumanMessage(content="A different research problem")]},
    {"tools": [{"type": "function", "function": {"name": "read_source", "parameters": {"type": "object"}}}]},
    {"output_limit": 1000},
    {"parameters": {"temperature": 0.5}},
])
def test_format_repair_cannot_change_original_context_before_paid_send(tmp_path, monkeypatch, changed):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, (json.dumps(ORIGINAL), "stop", 10), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    with pytest.raises(FrameworkError) as failure:
        repair(calls, **changed)
    assert failure.value.code in {"identity_conflict", "unbound_context"}
    assert len(sent) == 1 and len(calls.rows()) == 1


def test_duplicate_keys_are_ambiguous_and_cannot_authorize_paid_repair(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    ambiguous = '{"action":"dispatch","action":"STOP","reason":"Insufficient evidence"}'
    sent = install_sender(monkeypatch, (ambiguous, "stop", 10), (json.dumps(FIXED), "stop", 20))
    calls = AsyncCalls(repo)
    invoke(calls, "original")
    clock.advance()
    with pytest.raises(FrameworkError) as failure:
        repair(calls)
    assert failure.value.code == "format_repair_ineligible"
    assert len(sent) == 1 and len(calls.rows()) == 1


def test_enum_word_used_as_scope_identity_is_never_case_normalized(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=2)
    original = {'action':'DISPATCH','role':'evidence','work_kind':'acquire','targets':['METHOD'],'reason':'Read the authorized evidence'}
    changed = dict(original,action='dispatch',targets=['method'])
    sent = install_sender(monkeypatch,(json.dumps(original),'stop',10),
        *((json.dumps(changed),'stop',20) for _ in range(2)))
    calls=AsyncCalls(repo)
    invoke(calls,'original'); clock.advance()
    with pytest.raises(FrameworkError) as failure: repair(calls)
    assert failure.value.code=='scientific_change_in_format_repair'
    assert len(sent)==3
