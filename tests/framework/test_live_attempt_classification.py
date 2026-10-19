"""No-network current-state classification and frozen read-only collection."""
import asyncio
from copy import deepcopy
import json

import pytest

from tools.framework_live_attempt import _classify_signal, _read_control_snapshot
from tools.framework_live_snapshot import ReadOnlyWorkspace, collect


def observation(**overrides):
    control = {"verified": True, "run": {"stopped": True, "stop_reason": None},
        "active_failures": [], "historical_failures": [], "pending_task_ids": [], "resource_waits": [],
        "scientific_blockers": [], "legal_actions": [], "eligibility": {"complete": False}}
    control.update(overrides)
    return {"control": control, "tasks": [{"failure": "invalid_model_output"}]}


@pytest.mark.parametrize("control,expected", [
    ({"eligibility": {"complete": True}}, "proposal_complete"),
    ({"run": {"stopped": False}}, "in_progress"),
    ({"pending_task_ids": ["pending"]}, "in_progress"),
    ({"active_failures": [{"code": "interaction_coverage"}]}, "engineering_protocol"),
    ({"active_failures": [{"code": "identity_conflict"}]}, "engineering_protocol"),
    ({"resource_waits": [{"code": "not_sent"}]}, "engineering_provider"),
    ({"resource_waits": [{"code": "outcome_unknown"}], "eligibility": {"complete": True}}, "engineering_provider"),
    ({"active_failures": [{"code": "context_capacity"}]}, "engineering_capacity"),
    ({"verified": False, "reason": "snapshot_changed"}, "indeterminate"),
    ({"eligibility": {"complete": False, "error": "stale manifest"}}, "indeterminate"),
    ({"scientific_blockers": ["current-negative-review"]}, "scientific_rejection"),
    ({"scientific_blockers": ["current-candidate"],
      "active_failures": [{"code": "revision_scope"}, {"code": "unbound_source"}]},
     "scientific_rejection"),
    ({"run": {"stopped": True, "stop_reason": "only legal action is stop"}}, "scientific_no_action"),
    ({"menu_collapse": True}, "engineering_menu_collapse"),
])
def test_current_facts_override_saved_failures(control, expected):
    result = _classify_signal(observation(**control), {"failures": [{"code": "invalid_schema"}],
        "resource_waits": {"old": {"code": "not_sent"}}}, {"code": "connection_error"})
    assert result["category"] == expected
    assert set(result["historical_failure_codes"]) == {"invalid_model_output", "invalid_schema", "connection_error"}


def test_scientific_blockers_with_submission_failures_are_scientific_rejection():
    state = observation(
        scientific_blockers=["current-candidate"],
        active_failures=[{"code": "revision_scope"}, {"code": "unbound_source"}],
    )
    result = _classify_signal(state, None, None)
    assert result["category"] == "scientific_rejection"
    assert result["scientific_hits"] == ["revision_scope", "unbound_source"]


def test_historical_source_rejection_is_not_terminal_scientific_rejection():
    state = observation()
    state["review_verdicts"] = [{"verdict": "rejected"}]
    assert _classify_signal(state, None, None)["category"] == "scientific_no_action"
    assert _classify_signal({}, None, None)["category"] == "indeterminate"


def test_scientific_blocker_identifiers_do_not_refresh_defect_signature():
    first = _classify_signal(observation(scientific_blockers=["review-run-a"]), None, None)
    second = _classify_signal(observation(scientific_blockers=["review-run-b"]), None, None)
    assert first["defect_signature"] == second["defect_signature"]


def test_missing_frozen_environment_does_not_use_current_python(tmp_path):
    assert _read_control_snapshot(tmp_path, {}) == {"verified": False, "reason": "frozen_interpreter_missing"}


def test_collection_handles_corrected_failure_and_exact_delivery(tmp_path, monkeypatch):
    from edara.framework.providers.proposal_fake import ProposalFakeModel
    from edara.framework.providers.science_fake import visible
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.version import source_version
    from test_review_loop import loop_run
    from test_framework_proposal_evaluation import configuration
    from test_live_profile import public_case

    repo = loop_run(tmp_path)
    calls = AsyncCalls(repo)
    worker = ProposalFakeModel._science_worker
    failed = []

    def answer(messages):
        name, draft = worker(messages)
        prompt, context, _ = visible(messages)
        if name == "ProposalDraft" and prompt["work_kind"] == "check_candidate" and not failed:
            failed.append(context["package"]["task_id"])
            del draft["assessment"]["reason"]
        return name, draft

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    asyncio.run(run(repo, calls))
    assert repo.observe().stopped
    readonly = ReadOnlyWorkspace(repo.workspace.root).run(repo.run_id)
    with repo.workspace.connection() as db:
        public = public_case(repo._goal(db, "method")["problem"]["question"])
    monkeypatch.setattr(readonly, "live_config", lambda: configuration(public))
    before = calls.rows()
    snapshot = collect(readonly, source_version())
    assert snapshot["verified"], snapshot
    assert snapshot["inactive_failures"][failed[0]] == "handled"
    assert not snapshot["active_failures"]
    assert snapshot["eligibility"]["complete"], snapshot
    assert _classify_signal({"control": snapshot}, None, None)["category"] == "proposal_complete"
    assert calls.rows() == before
    with readonly.workspace.connection() as db:
        with pytest.raises(Exception, match="readonly"):
            db.execute("UPDATE runs SET stopped=0 WHERE run_id=?", (repo.run_id,))
    assert not collect(readonly, "wrong-source")["verified"]

    original_observe = readonly.observe
    def cancelled_successor():
        result = original_observe()
        for item in result.research[0]["proposal"]["review_submission_feedback"]:
            if item["original_task_id"] == failed[0]:
                item.update(status="in_correction", successor_task_ids=["cancelled-successor"])
        return result
    monkeypatch.setattr(readonly, "observe", cancelled_successor)
    assert any(f["task_id"] == failed[0] for f in collect(readonly, source_version())["active_failures"])
    monkeypatch.setattr(readonly, "observe", original_observe)

    getter = readonly._any_artifact
    def stale(db, identity):
        value = deepcopy(getter(db, identity))
        if value["kind"] == "manifest":
            value["current"] = False
        return value
    monkeypatch.setattr(readonly, "_any_artifact", stale)
    snapshot = collect(readonly, source_version())
    # The current manifest is absent/stale; it can never produce success.
    assert not snapshot["eligibility"]["complete"]
    assert _classify_signal({"control": snapshot}, None, None)["category"] == "indeterminate"

    monkeypatch.setattr(readonly, "_any_artifact", getter)
    original_observe = readonly.observe
    def changing():
        result = original_observe()
        with repo.workspace.transaction() as db:
            db.execute("UPDATE runs SET stop_reason='concurrent update' WHERE run_id=?", (repo.run_id,))
        return result
    monkeypatch.setattr(readonly, "observe", changing)
    assert collect(readonly, source_version()) == {"verified": False, "reason": "snapshot_changed"}
