"""X98 UI adapters preserve explicit policy and keep heavy evidence deferred."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy.search_obligations import PROTOCOL, CORE_PROTOCOL, CANDIDATE_PROTOCOL
from edara.framework.topic import service as topic_service
from edara.framework.ui.profiles import ProfileStore
from edara.framework.ui.server import create_app
from tests.framework.test_research_api import _legacy
from tests.framework.test_workbench_browser import _seed


def obligation_fixture():
    return {"protocol":PROTOCOL, "status":"atom_search_required",
            "topic_search":{"completed":True,"count":1,"status":"searched_no_hits",
                            "searches":[{"response":"large historical query body"*1000}]},
            "atoms":{"required":3,"completed":1,"pending":2,
                     "targets":[{"atom_id":"a","history":"large deferred evidence body"*1000}]},
            "blocking_reasons":["atom_search_required"],
            "scientific_sufficiency":"not_determined","support_gap_closed":False}


def test_explicit_profile_freezes_policy_without_upgrading_immutable_legacy(tmp_path):
    store = ProfileStore(tmp_path/"data")
    legacy = store.save_execution("legacy", {"mode":"fake"}, expected_version=None, idempotency_key="legacy")
    original = deepcopy(legacy)
    assert "evidence_search_policy" not in store.resolve_execution(legacy["version_id"])
    saved = store.save_execution("legacy", {"mode":"fake","evidence_search_policy":PROTOCOL},
        expected_version=legacy["version_id"],idempotency_key="explicit-policy")
    frozen = store.resolve_execution(saved["version_id"])
    assert frozen["evidence_search_policy"] == PROTOCOL
    assert frozen["require_supplementary_search"] is True
    assert frozen["runtime_config_schema"] == "execution-config/v1"
    assert saved["version_id"] != legacy["version_id"]
    old = store._read(legacy["version_id"],"execution",store._index())
    assert old["payload"] == original["payload"]
    assert "evidence_search_policy" not in store.resolve_execution(legacy["version_id"])
    assert not store.validate_execution({"mode":"fake","evidence_search_policy":"invented-policy"})["valid"]


def test_new_topic_api_declares_policy_without_starting_research(tmp_path):
    app = create_app([],data_root=tmp_path/"data")
    with TestClient(app) as client:
        response=client.post("/api/topics",data={"topic":"A bounded research question","mode":"scout"})
        assert response.status_code == 200,response.text
        value=response.json()
        assert value["evidence_search_policy"] == CANDIDATE_PROTOCOL
        workspace=Path(value["workspace"])
        assert topic_service.read(workspace)["evidence_search_policy"] == CANDIDATE_PROTOCOL
        db=Database(workspace/"research.db")
        try:
            assert RuntimeService(db.conn).executions() == []
        finally:db.close()
        invalid=client.post("/api/topics",data={"topic":"Invalid policy topic","mode":"scout","evidence_search_policy":"invented-policy"})
        assert invalid.status_code == 422
        assert not (tmp_path/"data/topics"/topic_service.slug("Invalid policy topic")).exists()


def test_start_adapter_propagates_new_topic_declaration_but_preserves_replay(tmp_path,monkeypatch):
    app=create_app([],data_root=tmp_path/"data")
    captured=[]
    monkeypatch.setattr(app.state.policy_workers,"start",lambda workspace,config,**kwargs:
        captured.append(deepcopy(config)) or {"status":"captured-only"})
    with TestClient(app) as client:
        created=client.post("/api/topics",data={"topic":"A fresh topic declaration","mode":"scout"}).json()
        path=Path(created["workspace"])
        database=Database(path/"research.db")
        try:
            runtime=RuntimeService(database.conn)
            runtime.initialize()
            original=runtime.submit({"kind":"policy"},idempotency_key="old-key",budget_microusd=1000,config={"mode":"live"})
            before=runtime.get_execution(original["execution_id"])["config"]
        finally:database.close()
        endpoint="/api/runs/"+created["run_id"]+"/policy-runs/start"
        replay=client.post(endpoint,json={"mode":"live","budget_microusd":1000,"idempotency_key":"old-key"})
        assert replay.status_code == 202,replay.text
        assert "evidence_search_policy" not in captured[-1]
        fresh=client.post(endpoint,json={"mode":"live","budget_microusd":1000,"idempotency_key":"new-key"})
        # New v2 dispatch needs an explicit round; replay keeps the legacy request.
        assert fresh.status_code == 422,fresh.text
        assert fresh.json()['detail']['code']=='research_round_required'
        assert len(captured)==1
        database=Database(path/"research.db")
        try:
            assert RuntimeService(database.conn).get_execution(original["execution_id"])["config"] == before
            assert len(RuntimeService(database.conn).executions()) == 1
        finally:database.close()


def test_legacy_topic_start_adapter_does_not_invent_search_policy(tmp_path,monkeypatch):
    workspace=_legacy(tmp_path/"legacy")
    app=create_app([workspace],data_root=tmp_path/"data")
    captured=[]
    monkeypatch.setattr(app.state.policy_workers,"start",lambda workspace,config,**kwargs:
        captured.append(deepcopy(config)) or {"status":"captured-only"})
    before=(workspace/"topic.json").read_bytes() if (workspace/"topic.json").exists() else None
    with TestClient(app) as client:
        run=client.get("/api/runs").json()["runs"][0]["run_id"]
        response=client.post("/api/runs/"+run+"/policy-runs/start",json={"mode":"fake","idempotency_key":"legacy"})
        assert response.status_code == 202,response.text
        assert "evidence_search_policy" not in captured[-1]
    assert ((workspace/"topic.json").read_bytes() if (workspace/"topic.json").exists() else None) == before


def test_current_summary_uses_exact_active_version_and_defers_heavy_obligations(tmp_path,monkeypatch):
    from edara.framework.policy import search_obligations
    from edara.framework.ui import current
    item=_seed(tmp_path/"data","fixture","Generic current topic")
    app=create_app([item["path"]],data_root=tmp_path/"data")
    monkeypatch.setattr(current,"_tree",lambda conn:{"enabled":True,"active_version_ids":[item["blocked"]["version_id"]]})
    calls=[]
    def projection(conn,*,version_id=None):
        calls.append(version_id)
        value = obligation_fixture()
        if version_id != item["blocked"]["version_id"]:
            value["atoms"].update(required=97,completed=0,pending=97)
        return value
    monkeypatch.setattr(search_obligations,"projection",projection)
    db=item["path"]/"research.db"
    before=hashlib.sha256(db.read_bytes()).hexdigest()
    with TestClient(app) as client:
        response=client.get("/api/runs/"+item["run"]+"/workbench-state")
        assert response.status_code == 200,response.text
        value=response.json()["policy"]["search_obligations"]
        # R1 qualification may also use this shared verifier for exact parents.
        # Distinct fixture counts prove the UI still projects its active version.
        assert item["blocked"]["version_id"] in calls
        assert value["version_id"] == item["blocked"]["version_id"]
        assert value["atoms"] == {"required":3,"completed":1,"pending":2}
        assert value["topic_search"] == {"completed":True,"count":1,"status":"searched_no_hits"}
        assert value["scientific_sufficiency"] == "not_determined"
        assert value["support_gap_closed"] is False
        assert value["detail_url"].endswith("/atom-evidence")
        assert "large deferred evidence body" not in response.text
        assert "large historical query body" not in response.text
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
