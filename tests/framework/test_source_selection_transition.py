"""Same-round source-policy activation uses ordinary R2 control and receipts."""
from copy import deepcopy
import json
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.policy import research_rounds as rounds
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_retained_liabilities import captured_rejection, authorized_config, liability_rows


def parent_fixture(research, *, retained=False):
    db,service,contract=research
    original=captured_rejection(db,budget=CAP) if retained else None
    authorization=authorized_config(db,original["execution_id"],original["operation_id"])["retained_billing_liabilities"] if original else None
    requested=make_round_request(db,service,contract,
        predecessor=original["execution_id"] if original else None,authorization=authorization)
    receipt=start_round(db,rounds.preview(db.conn,requested))
    runtime=RuntimeService(db.conn)
    config={**policy_config(receipt),"profile_binding":{"author":"fixture-author","critic":"fixture-critic"}}
    parent=runtime.submit({"kind":"policy","policy_run_id":"policy-fixture-original","request":{"steps":3}},idempotency_key="parent-policy",source="cli",
                          budget_microusd=CAP,config=config)
    runtime.control(parent["execution_id"],"pause",expected_control_revision=0,idempotency_key="pause-parent")
    parent=runtime.get_execution(parent["execution_id"])
    request={"predecessor_execution_id":parent["execution_id"],"predecessor_config_sha256":parent["config_sha256"],
        "expected_control_revision":parent["control_revision"],"round_id":receipt["round_id"],
        "source_selection_policy":{"protocol":"topic-core-sources/v1","max_sources":12},
        "authorization_id":"fixture-explicit-source-policy","authorization_sha256":"a"*64,
        "reason":"Choose independently reviewed core sources while retaining the same round and budget."}
    return db,runtime,parent,request,original


@pytest.mark.parametrize("retained",[False,True])
def test_readonly_preview_atomic_handoff_and_exact_retry_preserve_history_and_budget(research,retained):
    db,runtime,parent,request,original=parent_fixture(research,retained=retained)
    original_config=db.fetchone("SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?",(parent["execution_id"],))
    budget=runtime.budget()
    calls=db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    liability=liability_rows(db.conn,original["operation_id"]) if original else None
    changes=db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        proposed=rounds.source_selection_transition_preview(db.conn,request)
        assert db.conn.total_changes==changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    result=rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="activate-source-policy",actor="fixture-user")
    successor=runtime.get_execution(result["execution_id"])
    assert successor["status"]=="queued" and successor["config"]["round_id"]==request["round_id"]
    assert successor["command"]["policy_run_id"]!=parent["command"]["policy_run_id"]
    assert {k:v for k,v in successor["command"].items() if k!="policy_run_id"}=={k:v for k,v in parent["command"].items() if k!="policy_run_id"}
    assert successor["config"]["profile_binding"]==parent["config"]["profile_binding"]
    assert successor["config"]["retained_billing_liabilities"]==parent["config"]["retained_billing_liabilities"]
    after=runtime.get_execution(parent["execution_id"])
    assert after["status"]=="stopped" and after["desired_control"]=="stop"
    assert after["control_revision"]==parent["control_revision"]+1
    assert dict(db.fetchone("SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?",(parent["execution_id"],)))==dict(original_config)
    assert runtime.budget()==budget and db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==calls
    if original:
        assert liability_rows(db.conn,original["operation_id"])==liability
    transition=result["source_selection_transition"]
    assert transition["predecessor_execution_id"]==parent["execution_id"]
    assert transition["successor_execution_id"]==successor["execution_id"]
    assert transition["predecessor_policy_run_id"]==parent["command"]["policy_run_id"]
    assert transition["successor_policy_run_id"]==successor["command"]["policy_run_id"]
    assert transition["holds_released"] is False and transition["budget_granted"] is False
    rows_before=list(db.conn.iterdump())
    assert rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="activate-source-policy",actor="fixture-user")==result
    assert list(db.conn.iterdump())==rows_before
    # The underlying submit is independently idempotent after the parent has stopped.
    assert runtime.submit(proposed["command"],idempotency_key="activate-source-policy",source="cli",actor="fixture-user",
        budget_microusd=proposed["budget_microusd"],config=proposed["config"])["execution_id"]==successor["execution_id"]
    with pytest.raises(FrameworkError):
        rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="duplicate-activation",actor="fixture-user")
    with pytest.raises(FrameworkError):
        runtime.control(parent["execution_id"],"resume",expected_control_revision=after["control_revision"],idempotency_key="resume-old")
    assert rounds.source_selection_policy(db.conn)==request["source_selection_policy"]


@pytest.mark.parametrize("field,value",[("profile_binding",{"author":"other","critic":"fixture-critic"}),
    ("budget_microusd",CAP+1),("round_id","round-other"),("retained_billing_liabilities",{}),
    ("source","system")])
def test_direct_submit_cannot_expand_transition_authority(research,field,value):
    db,runtime,parent,request,_=parent_fixture(research)
    proposed=rounds.source_selection_transition_preview(db.conn,request)
    config=deepcopy(proposed["config"]);budget=proposed["budget_microusd"];source="cli"
    if field=="budget_microusd":
        budget=value
    elif field=="source":
        source=value
    else:
        config[field]=value
    before=list(db.conn.iterdump())
    with pytest.raises(FrameworkError):
        runtime.submit(proposed["command"],idempotency_key="invalid-transition",source=source,config=config,budget_microusd=budget)
    assert list(db.conn.iterdump())==before
    assert runtime.get_execution(parent["execution_id"])["status"]=="paused"


@pytest.mark.parametrize("defect",["revision","lease","other_authority","core_set","new_unknown","budget"])
def test_transition_requires_current_quiescent_unfrozen_round(research,defect):
    db,runtime,parent,request,original=parent_fixture(research,retained=True)
    proposed=rounds.source_selection_transition_preview(db.conn,request)
    if defect=="revision":
        runtime.control(parent["execution_id"],"pause",expected_control_revision=parent["control_revision"],idempotency_key="another-pause")
    elif defect=="lease":
        runtime.claim_owner("another-owner")
    elif defect=="other_authority":
        runtime.submit(parent["command"],idempotency_key="another-policy",source="cli",config=parent["config"],budget_microusd=CAP)
    elif defect=="core_set":
        from edara.framework.policy import topic_core
        topic_core.initialize(db.conn)
        db.execute("INSERT INTO policy_topic_core_records VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("fixture-old-core",request["round_id"],"core_draft",None,"frozen","{}","{}","fixture","fixture","recorded","fixture"))
        db.conn.commit()
    elif defect=="new_unknown":
        # A separate zero-cost uncertain attempt remains blocking despite the named retained rejection.
        attempt=dict(db.fetchone("SELECT * FROM execution_attempts WHERE operation_id=?",(original["operation_id"],)))
        attempt.update(number=2,transport_status="outcome_unknown",billing_status="billing_unknown",quote_microusd=0,held_microusd=0)
        fields=list(attempt)
        db.execute("INSERT INTO execution_attempts("+",".join(fields)+") VALUES("+",".join("?" for _ in fields)+")",
                   tuple(attempt[key] for key in fields))
        db.conn.commit()
    else:
        runtime.grant("topic",1,idempotency_key="additional-budget")
    before=list(db.conn.iterdump())
    with pytest.raises(FrameworkError):
        rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="blocked-transition")
    assert list(db.conn.iterdump())==before


def test_activation_cannot_be_sneaked_into_an_existing_round_or_downgraded(research):
    db,runtime,parent,request,_=parent_fixture(research)
    with pytest.raises(FrameworkError,match="explicit paused-parent transition"):
        runtime.submit(parent["command"],idempotency_key="silent-upgrade",source="cli",budget_microusd=CAP,
                       config={**parent["config"],"source_selection_policy":request["source_selection_policy"]})
    proposed=rounds.source_selection_transition_preview(db.conn,request)
    rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="explicit-upgrade")
    with pytest.raises(FrameworkError,match="retain the round"):
        runtime.submit(parent["command"],idempotency_key="policy-downgrade",source="cli",budget_microusd=CAP,config=parent["config"])
    # Publication without an execution context still sees the activated source Gate.
    assert rounds.source_selection_policy(db.conn)==request["source_selection_policy"]
    from edara.framework.research.service import ResearchService
    from tests.framework.test_research_versions import idea_request
    service=ResearchService(db.conn)
    before_versions=db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"]
    with pytest.raises(FrameworkError):
        service.create_version(idea_request(service.current_contract()))
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"]==before_versions
    with pytest.raises(FrameworkError,match="predates"):
        rounds.require_active_execution(db.conn,parent)


def test_handoff_rolls_back_successor_if_parent_control_cannot_commit(research,monkeypatch):
    db,runtime,parent,request,_=parent_fixture(research)
    proposed=rounds.source_selection_transition_preview(db.conn,request)
    before=list(db.conn.iterdump())
    def fail_control(*args,**kwargs):
        raise FrameworkError("fixture_control_failure","Do not commit half a handoff")
    monkeypatch.setattr(RuntimeService,"control",fail_control)
    with pytest.raises(FrameworkError,match="half a handoff"):
        rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="rollback-handoff")
    assert list(db.conn.iterdump())==before


def test_cli_engineering_continuation_inherits_policy_but_not_activation_marker(research,monkeypatch):
    from types import SimpleNamespace
    from edara.framework.policy import cli
    db,runtime,parent,request,_=parent_fixture(research)
    proposed=rounds.source_selection_transition_preview(db.conn,request)
    receipt=rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="cli-source-activation")
    runtime.finish(receipt["execution_id"],"failed",error="Fixture failure after source-policy activation")
    captured={}
    def build(workspace,config):
        captured.update(config)
        return SimpleNamespace(policy=None,dispatcher=None,audit=None,config=config,close=lambda:None)
    class NoDispatchLoop:
        def __init__(self,*args,**kwargs):
            pass
        def run(self):
            return {"status":"dry_run"}
    monkeypatch.setattr(cli,"build_runtime",build)
    monkeypatch.setattr(cli,"PolicyLoop",NoDispatchLoop)
    assert cli.main(["run","--workspace",str(db.path.parent),"--mode","fake","--round-id",request["round_id"],
        "--continuation-from",receipt["execution_id"],"--budget-microusd",str(CAP)])==0
    assert captured["engineering_predecessor_execution_id"]==receipt["execution_id"]
    assert captured["source_selection_policy"]==request["source_selection_policy"]
    assert "source_selection_transition" not in captured


def legacy_unstarted_transition(research,monkeypatch):
    db,runtime,parent,request,original=parent_fixture(research,retained=True)
    # Reproduce the previously applied v1 behavior through its original R2 path.
    with monkeypatch.context() as patch:
        patch.setattr(rounds,"SOURCE_SELECTION_TRANSITION","source-selection-transition/v1")
        patch.setattr(rounds,"_source_transition_command",lambda command,config:dict(command))
        proposed=rounds.source_selection_transition_preview(db.conn,request)
        legacy=rounds.apply_source_selection_transition(db.conn,proposed,idempotency_key="original-v1-transition")
    queued=runtime.get_execution(legacy["execution_id"])
    repair={"predecessor_execution_id":queued["execution_id"],"predecessor_config_sha256":queued["config_sha256"],
        "expected_control_revision":queued["control_revision"],"round_id":request["round_id"],
        "authorization_id":"explicit-run-binding-replacement","authorization_sha256":"b"*64,
        "reason":"Replace an unstarted Policy run identity while preserving the original scientific scope."}
    return db,runtime,parent,queued,proposed,legacy,repair,original


def test_unstarted_v1_replacement_preserves_original_rows_and_loop_uses_a_new_run(research,monkeypatch):
    from edara.framework.execution.retained_liabilities import unstarted_replacement_preview,apply_unstarted_replacement
    from edara.framework.execution.context import execution_scope
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.p1a.db import now
    db,runtime,parent,queued,old_preview,old_receipt,request,original=legacy_unstarted_transition(research,monkeypatch)
    old_loop=PolicyLoop(db.path.parent,None,None,mode="fake",budget_microusd=CAP,
        run_id=parent["command"]["policy_run_id"],resume=False,execution_id=parent["execution_id"])
    old_loop._record_run()
    old_loop.db.execute("UPDATE policy_runs SET status='paused' WHERE policy_run_id=?",(old_loop.run_id,))
    old_loop.db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,observation_json,action,decision_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("old-paused-step",old_loop.run_id,29,"step:29","fixture","{}","decide","{}","paused",now()))
    old_loop.db.conn.commit();old_loop.db.close()
    old_rows={"runs":[dict(r) for r in db.fetchall("SELECT * FROM policy_runs")],
              "steps":[dict(r) for r in db.fetchall("SELECT * FROM policy_steps")]}
    old_config=dict(db.fetchone("SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?",(queued["execution_id"],)))
    liabilities=liability_rows(db.conn,original["operation_id"]);budget=runtime.budget()
    calls=db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    changes=db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        proposed=unstarted_replacement_preview(db.conn,request)
        assert db.conn.total_changes==changes
    finally:db.conn.execute("PRAGMA query_only=OFF")
    repaired=apply_unstarted_replacement(db.conn,proposed,idempotency_key="replace-unstarted")
    new=runtime.get_execution(repaired["execution_id"])
    assert new["command"]["policy_run_id"]!=parent["command"]["policy_run_id"]
    assert new["config"]["engineering_predecessor_execution_id"]==queued["execution_id"]
    assert new["config"]["source_selection_policy"]==queued["config"]["source_selection_policy"]
    assert "source_selection_transition" not in new["config"]
    assert runtime.get_execution(queued["execution_id"])["status"]=="stopped"
    assert dict(db.fetchone("SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?",(queued["execution_id"],)))==old_config
    before_retry=list(db.conn.iterdump())
    assert apply_unstarted_replacement(db.conn,proposed,idempotency_key="replace-unstarted")==repaired
    assert rounds.apply_source_selection_transition(db.conn,old_preview,idempotency_key="original-v1-transition")==old_receipt
    assert list(db.conn.iterdump())==before_retry
    with pytest.raises(FrameworkError):
        runtime.control(queued["execution_id"],"resume",expected_control_revision=1,idempotency_key="restart-replaced")
    loop=PolicyLoop(db.path.parent,None,None,mode="fake",budget_microusd=CAP,
        run_id=new["command"]["policy_run_id"],resume=False,execution_id=new["execution_id"])
    with execution_scope(loop.db,kind="policy",execution_id=new["execution_id"]):
        loop._record_run()
        assert next(loop._step_numbers())==0
        recorded=dict(loop.db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?",(loop.run_id,)))
        assert recorded["execution_id"]==new["execution_id"]
        assert json.loads(recorded["config_json"])==new["config"]
        assert [dict(r) for r in loop.db.fetchall("SELECT * FROM policy_runs WHERE policy_run_id=?",(parent["command"]["policy_run_id"],))]==old_rows["runs"]
        assert [dict(r) for r in loop.db.fetchall("SELECT * FROM policy_steps")]==old_rows["steps"]
    loop.db.close()
    assert runtime.budget()==budget and db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==calls
    assert liability_rows(db.conn,original["operation_id"])==liabilities


@pytest.mark.parametrize("defect",["started","owned","child_job","policy_run","lease","config","run_budget","command","revision","unknown"])
def test_unstarted_replacement_rejects_work_or_scope_changes(research,monkeypatch,defect):
    from edara.framework.execution.retained_liabilities import unstarted_replacement_preview,apply_unstarted_replacement
    from edara.framework.p1a.db import now
    db,runtime,parent,queued,_,_,request,original=legacy_unstarted_transition(research,monkeypatch)
    proposed=unstarted_replacement_preview(db.conn,request)
    if defect=="started":
        db.execute("UPDATE jobs SET started_at=? WHERE job_id=?",(now(),queued["execution_id"]))
    elif defect=="owned":
        db.execute("UPDATE execution_state SET owner_epoch=3 WHERE execution_id=?",(queued["execution_id"],))
    elif defect=="child_job":
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,execution_id) VALUES(?,?,?,?,?,?,?,?)",
            ("unexpected-child","execution","fixture","fixture","queued","{}",now(),queued["execution_id"]))
    elif defect=="policy_run":
        from edara.framework.policy.loop import PolicyLoop
        loop=PolicyLoop(db.path.parent,None,None,mode="fake",budget_microusd=CAP,
            run_id=queued["command"]["policy_run_id"],resume=False,execution_id=queued["execution_id"])
        loop._record_run();loop.db.close()
    elif defect=="lease":runtime.claim_owner("unexpected-owner")
    elif defect=="config":
        proposed["config"]["mode"]="live"
        proposed["preview_id"]=digest({k:v for k,v in proposed.items() if k!="preview_id"})
    elif defect=="run_budget":
        proposed["budget_microusd"]+=1
        proposed["preview_id"]=digest({k:v for k,v in proposed.items() if k!="preview_id"})
    elif defect=="command":
        proposed["command"]["policy_run_id"]=parent["command"]["policy_run_id"]
        proposed["preview_id"]=digest({k:v for k,v in proposed.items() if k!="preview_id"})
    elif defect=="revision":
        db.execute("UPDATE execution_state SET control_revision=control_revision+1 WHERE execution_id=?",(queued["execution_id"],))
    elif defect=="unknown":
        attempt=dict(db.fetchone("SELECT * FROM execution_attempts WHERE operation_id=?",(original["operation_id"],)))
        attempt.update(number=2,transport_status="outcome_unknown",billing_status="billing_unknown",quote_microusd=0,held_microusd=0)
        fields=list(attempt)
        db.execute("INSERT INTO execution_attempts("+",".join(fields)+") VALUES("+",".join("?" for _ in fields)+")",
                   tuple(attempt[key] for key in fields))
    db.conn.commit()
    before=list(db.conn.iterdump())
    with pytest.raises(FrameworkError):
        apply_unstarted_replacement(db.conn,proposed,idempotency_key="invalid-replacement")
    assert list(db.conn.iterdump())==before


def test_unstarted_replacement_rolls_back_if_stop_fails(research,monkeypatch):
    from edara.framework.execution.retained_liabilities import unstarted_replacement_preview,apply_unstarted_replacement
    db,runtime,parent,queued,_,_,request,original=legacy_unstarted_transition(research,monkeypatch)
    proposed=unstarted_replacement_preview(db.conn,request)
    before=list(db.conn.iterdump())
    def fail(*args,**kwargs):raise FrameworkError("stop_failed","Do not publish half a replacement")
    monkeypatch.setattr(RuntimeService,"control",fail)
    with pytest.raises(FrameworkError,match="half a replacement"):
        apply_unstarted_replacement(db.conn,proposed,idempotency_key="rollback-replacement")
    assert list(db.conn.iterdump())==before
