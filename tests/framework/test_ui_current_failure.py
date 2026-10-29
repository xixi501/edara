"""A latest failed research root stays visible without loading operation bodies."""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.ui.server import Workspace,create_app
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_research_api import _legacy

BODY="ORIGINAL_MODEL_BODY_IS_LAZY"


def seed_failed(db):
    runtime=RuntimeService(db.conn)
    with execution_scope(db,kind="policy",config={"mode":"fake"},budget_microusd=1_000_000) as execution:
        operations,prepared=_prepare(db,"fixture-context-call","fixture-context-job",user=BODY*2000)
        operations.claim("fixture-context-call")
        body={"error":{"code":"context_length_exceeded",
            "message":"This model's maximum context length is 100 tokens; requested 120 tokens."}}
        raw=RawModelResponse(status_code=400,headers={},request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        operations.capture_raw("fixture-context-call",1,raw)
        with pytest.raises(FrameworkError) as failure:
            operations.process_saved("fixture-context-call")
        runtime.finish(execution["execution_id"],"failed",result={"status":"dispatch_failed","error":str(failure.value),
            "historical_payload":BODY*2000})
    return execution["execution_id"],prepared.quote.cost_bound_microusd


def test_current_failed_root_shows_saved_error_and_unknown_hold_without_large_operation(tmp_path,monkeypatch):
    workspace=_legacy(tmp_path/"topic")
    db=Database(workspace/"research.db")
    try:
        identity,held=seed_failed(db)
        before=list(db.conn.iterdump())
        def no_detail(*args,**kwargs):
            raise AssertionError("Current summary must not build the full operation or execution history")
        monkeypatch.setattr(OperationService,"get",no_detail)
        monkeypatch.setattr(RuntimeService,"executions",no_detail)
        with TestClient(create_app([workspace])) as client:
            response=client.get("/api/runs/"+Workspace(workspace).run_id+"/workbench-state")
            assert response.status_code==200,response.text
            value=response.json()
            assert value["research"]["artifacts"]==[] and value["policy"]["conclusions"]==[]
            execution=value["runtime"]["executions"][0]
            assert execution["execution_id"]==identity and execution["status"]=="failed"
            assert execution["current_task_binding"]=="latest_failed_root"
            assert execution["available_actions"]==[]
            failure=execution["failure"]
            assert failure["status"]=="dispatch_failed"
            assert "HTTP 400" in failure["message"] and "context" in failure["message"].lower()
            operation=failure["latest_operation"]
            assert operation["operation_id"]=="fixture-context-call"
            assert operation["http_status"]==400 and operation["error_code"]=="model_context_exceeded"
            assert operation["transport_status"]=="response_captured" and operation["billing_status"]=="billing_unknown"
            assert operation["held_microusd"]==held and operation["cost_microusd"]==0
            assert value["budget"]["unknown_hold_microusd"]==held
            assert execution["budget"]["unknown_hold_microusd"]==held
            assert operation["detail_url"].endswith("/operations/fixture-context-call")
            assert BODY not in response.text and len(response.content)<30000
        assert list(db.conn.iterdump())==before
    finally:
        db.close()


@pytest.mark.parametrize("next_status",["completed","paused"])
def test_newer_success_or_pause_does_not_resurrect_old_failure(tmp_path,next_status):
    workspace=_legacy(tmp_path/"topic")
    db=Database(workspace/"research.db")
    try:
        old,_=seed_failed(db)
        runtime=RuntimeService(db.conn)
        with execution_scope(db,kind="policy",config={"mode":"fake"},budget_microusd=1_000_000) as current:
            if next_status=="paused":
                runtime.control(current["execution_id"],"pause",expected_control_revision=0,idempotency_key="pause-current")
        with TestClient(create_app([workspace])) as client:
            value=client.get("/api/runs/"+Workspace(workspace).run_id+"/workbench-state").json()
        assert not any(item.get("failure") for item in value["runtime"]["executions"])
        assert not any(item["execution_id"]==old for item in value["runtime"]["executions"])
        if next_status=="paused":
            assert value["runtime"]["executions"][0]["status"]=="paused"
        else:
            assert value["runtime"]["executions"]==[]
        assert runtime.get_execution(old)["status"]=="failed"
    finally:
        db.close()


def test_current_plan_origin_cannot_resurrect_failure_after_newer_success(tmp_path,monkeypatch):
    from edara.framework.ui.current import _runtime
    workspace=_legacy(tmp_path/"topic")
    db=Database(workspace/"research.db")
    try:
        old,_=seed_failed(db)
        monkeypatch.setattr("edara.framework.policy.current_state._plan",
            lambda conn,observation:{"job_id":old,"version_id":"existing-plan"})
        failed,current=_runtime(db.conn,{"artifacts":[]},{})
        assert failed["executions"][0]["current_task_binding"]=="latest_failed_root"
        assert current is None, "A terminal error display must not take ownership of the current scientific task"
        with execution_scope(db,kind="policy",config={"mode":"fake"},budget_microusd=1_000_000):
            pass
        projection,current=_runtime(db.conn,{"artifacts":[]},{})
        assert projection["executions"]==[]
        assert current is None
    finally:
        db.close()
