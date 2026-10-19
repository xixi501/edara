"""Native creation cannot erase an existing validation or unknown subject."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.profiles.live import settings
from edara.framework.providers import live
from edara.framework.storage import live_repository
from edara.framework.storage.proposal_repository import create_proposal_run
from test_live_profile import PARSER
from test_scientific_continuation import facts, pause_after_http_error
import test_validation_scope


def scoped_predecessor(tmp_path, monkeypatch):
    # Keep a real fake-provider unknown in the original B subject before the
    # first validation activation. Only its already-ended fixture lifecycle
    # is seeded; no response, send count, reservation or retry is fabricated.
    original_stage = test_validation_scope.later_stage
    def with_unknown(*args, **kwargs):
        fixture, inputs = original_stage(*args, **kwargs)
        origin = fixture.repo
        origin.pause(False)
        task = fixture.dispatch("candidate")
        async def lost(prepared, profile):
            fixture.sent.append(prepared)
            raise FrameworkError("outcome_unknown", "Original candidate B has an unconfirmed fake-provider send.")
        monkeypatch.setattr(live, "send_raw", lost)
        with pytest.raises(FrameworkError) as lost_response:
            fixture.execute(task)
        assert lost_response.value.code == "outcome_unknown"
        origin.report_failure(task.task_id, "outcome_unknown", str(lost_response.value))
        with origin.workspace.transaction() as db:
            db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
                       ("Ended offline fixture retaining its original unresolved operation.", origin.run_id))
        monkeypatch.setattr(live, "send_raw", fixture.send)
        return fixture, inputs
    monkeypatch.setattr(test_validation_scope, "later_stage", with_unknown)
    fixture, origin = test_validation_scope.fresh_scope(tmp_path, monkeypatch)
    pause_after_http_error(fixture, monkeypatch)
    return fixture, origin


@pytest.mark.parametrize("route", ["drop_both", "drop_plan_same_scope", "direct_proposal_drop_scope", "direct_proposal_missing_plan"])
def test_native_creation_cannot_drop_scoped_handoff(route, tmp_path, monkeypatch):
    fixture, origin = scoped_predecessor(tmp_path, monkeypatch)
    source = fixture.repo
    before_source, before_origin = facts(source), facts(origin)
    budget, sends = fixture.calls.ledger.summary(), len(fixture.sent)
    with source.workspace.connection() as db:
        runs = [tuple(row) for row in db.execute("SELECT * FROM runs ORDER BY run_id")]
        bindings = [tuple(row) for row in db.execute("SELECT * FROM research_run_bindings ORDER BY run_id,target_id")]
        scopes = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
        metadata = [tuple(row) for row in db.execute("SELECT * FROM metadata ORDER BY key")]
        subjects = source._goal(db, "method")["subjects"]
        unknown = [dict(row) for row in db.execute("SELECT * FROM operations WHERE phase='outcome_unknown'")]
        assert len(unknown) == 1 and unknown[0]["send_count"] == 1
        assert unknown[0]["response_ref"] is None and unknown[0]["hold"] > 0
        task = json.loads(db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?",
                                    (unknown[0]["run_id"], unknown[0]["task_id"])).fetchone()[0])
        assert task["subject_id"] in {row["subject_id"] for row in subjects}
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?",
                          (source.run_id,)).fetchone()[0] == "current"
    config = (fixture.config if route in {"drop_plan_same_scope", "direct_proposal_missing_plan"} else
              fixture.config.model_copy(update={"scientific_validation": None}))
    with pytest.raises(FrameworkError) as rejected:
        if route in {"direct_proposal_drop_scope", "direct_proposal_missing_plan"}:
            policy = config.models["policy"]
            create_proposal_run(source.workspace, "live_proposal", "shared-campaign", policy.account_id,
                scope_limit=config.campaign_limit_microusd, rate_group=policy.rate_group,
                settings=settings(config, PARSER), predecessor_run_id=source.run_id,
                handoff_paused_predecessor=True)
        else:
            live_repository.create_live_run(source.workspace, "shared-campaign", config, PARSER,
                predecessor_run_id=source.run_id, handoff_paused_predecessor=True,
                expected_scientific_continuation=None)
    assert rejected.value.code == "invalid_continuation_changes"
    with source.workspace.connection() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM runs ORDER BY run_id")] == runs
        assert [tuple(row) for row in db.execute("SELECT * FROM research_run_bindings ORDER BY run_id,target_id")] == bindings
        assert [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")] == scopes
        assert [tuple(row) for row in db.execute("SELECT * FROM metadata ORDER BY key")] == metadata
        assert source._goal(db, "method")["subjects"] == subjects
        assert [dict(row) for row in db.execute("SELECT * FROM operations WHERE phase='outcome_unknown'")] == unknown
    assert facts(source) == before_source and facts(origin) == before_origin
    assert fixture.calls.ledger.summary() == budget and len(fixture.sent) == sends

