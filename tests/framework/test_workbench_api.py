from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.responsibility import read_mandate
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.service import ResearchService
from edara.framework.ui.research_api import register_research_routes
from edara.framework.ui.execution_api import register_execution_routes
from edara.framework.ui.server import Workspace
from edara.framework.ui.workbench_api import register_workbench_routes
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def client_for(path):
    workspace = Workspace(path)
    app = FastAPI()
    app.state.policy_defaults = {}
    app.state.research_review_factory = None
    app.state.execution_submitters = {}
    def get(identity):
        if identity != workspace.run_id:
            raise HTTPException(404, "unknown fixture workspace")
        return workspace
    register_research_routes(app, get)
    register_execution_routes(app, get)
    register_workbench_routes(app, get)
    return TestClient(app), "/api/runs/" + workspace.run_id


def dump(path):
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as conn:
        return "\n".join(conn.iterdump())


def test_ineligible_review_with_string_blockers_is_a_readable_workbench_state(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    qualification = approve(db, service, version, overrides={"grounding": "partial"})
    assert qualification["qualification"] == "ineligible"
    assert any(isinstance(item, str) for item in qualification["blocking_reasons"])
    client, prefix = client_for(db.path.parent)
    before = dump(db.path)
    response = client.get(prefix + "/workbench-state")
    assert response.status_code == 200, response.text
    observed = response.json()["research"]["candidates"][0]["eligibility"]
    assert observed["blocking_reasons"] == qualification["blocking_reasons"]
    detail = client.get(prefix + '/versions/' + version['version_id']).json()
    promote = next(item for item in detail["ui_actions"] if item["action"] == "promote")
    assert promote["enabled"] is False
    assert dump(db.path) == before


def contract_request(expected=None, *, key="save-contract", topic="Explicit bounded research"):
    return {"payload": {"topic": topic,
        "questions": [{"rq_id": "rq-1", "question": "Does the declared contrast change the outcome?"},
                      {"rq_id": "rq-2", "question": "Does it extend beyond these conditions?"}],
        "scope_rq_ids": ["rq-1"],
        "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
        "user_constraints": ["Keep the conclusion prospective."], "exclusion": ["Unobserved population claims"]},
        "expected_version": expected, "idempotency_key": key, "reason": "Freeze the explicit human research scope",
        "execution_context": {"source": "human", "actor": "fixture-user"}}


def test_version_preview_is_read_only_and_save_uses_cas(research):
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    client, prefix = client_for(db.path.parent)
    request = idea_request(contract, head=original["version_id"], key="save-edited-version",
        payload={**original["payload"], "prediction": "The revised prospective contrast changes the recorded outcome."}).model_dump(mode="json")
    request["execution_context"] = {"source": "human", "actor": "fixture-user"}
    before = dump(db.path)
    preview = client.post(prefix + "/artifacts/idea-a/versions/preview", json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["changed"] and preview.json()["qualification"] == "not_evaluated"
    assert any(item["path"] == "/payload/prediction" for item in preview.json()["diff"])
    assert dump(db.path) == before
    saved = client.post(prefix + "/artifacts/idea-a/versions", json=request)
    assert saved.status_code == 200, saved.text
    version = saved.json()
    assert version["revision_number"] == 2 and version["version_id"] != original["version_id"]
    assert client.post(prefix + "/artifacts/idea-a/versions", json=request).json() == version
    conflict = client.post(prefix + "/artifacts/idea-a/versions", json={**request, "idempotency_key": "stale-edit"})
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "stale_snapshot"
    assert service.get_version(original["version_id"])["payload"] == original["payload"]
    from edara.framework.execution.store import has_table
    assert (not has_table(db.conn, "execution_operations")) or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
    old = client.get(prefix + "/versions/" + original["version_id"]).json()
    assert next(action for action in old["ui_actions"] if action["action"] == "edit")["enabled"] is False
    assert next(action for action in old["ui_actions"] if action["action"] == "restore")["enabled"] is True


def test_topic_contract_preview_bootstraps_without_ddl_and_save_is_idempotent(tmp_path):
    workspace = tmp_path / "new-topic"
    database = Database(workspace / "research.db")
    database.close()
    client, prefix = client_for(workspace)
    command = contract_request()
    before = dump(workspace / "research.db")
    assert client.get(prefix + "/topic-contract/versions").json() == {"current": None, "versions": []}
    preview = client.post(prefix + "/topic-contract/preview", json=command)
    assert preview.status_code == 200, preview.text
    assert preview.json()["affected_versions"] == [] and preview.json()["changed"]
    assert dump(workspace / "research.db") == before
    saved = client.post(prefix + "/topic-contract/versions", json=command)
    assert saved.status_code == 200, saved.text
    receipt = saved.json()
    assert receipt["version"]["version_id"] == preview.json()["proposed_version_id"]
    assert receipt["mandate"]["topic_contract_version"] == receipt["version"]["version_id"]
    assert client.post(prefix + "/topic-contract/versions", json=command).json() == receipt
    db = Database(workspace / "research.db")
    try:
        event = db.fetchone("SELECT payload FROM events WHERE kind='workbench_contract_saved'")
        assert json.loads(event["payload"]) == {"source": "human", "job_id": receipt["job_id"],
                                              "previous_version": None, "version_id": receipt["version"]["version_id"]}
        assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='workbench_contract_saved'")["n"] == 1
        assert not RuntimeService(db.conn).budget()["initialized"]
        from edara.framework.execution.store import has_table
        assert (not has_table(db.conn, "execution_operations")) or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
    finally:
        db.close()
    conflict = client.post(prefix + "/topic-contract/versions", json=contract_request(key="another-create"))
    assert conflict.status_code == 409


@pytest.mark.parametrize("boundary", ["mandate", "receipt"])
def test_contract_mandate_event_and_receipt_roll_back_together(research, monkeypatch, boundary):
    db, service, contract = research
    old_mandate = _ensure_mandate(db.conn, contract["version_id"])
    client, prefix = client_for(db.path.parent)
    command = contract_request(contract["version_id"], key="atomic-contract-edit")
    if boundary == "mandate":
        from edara.framework.ui import workbench_api
        original = workbench_api.ensure_mandate_32t
        def fail_after_mandate(*args, **kwargs):
            original(*args, **kwargs)
            raise FrameworkError("fixture_atomic_failure", "Fail after the new mandate was inserted")
        monkeypatch.setattr(workbench_api, "ensure_mandate_32t", fail_after_mandate)
    else:
        original = ResearchService._receipt
        def fail_after_receipt(instance, key, request, kind, job, result):
            original(instance, key, request, kind, job, result)
            if kind == "research_contract":
                raise FrameworkError("fixture_atomic_failure", "Fail after contract, mandate, event and receipt inserts")
        monkeypatch.setattr(ResearchService, "_receipt", fail_after_receipt)
    failed = client.post(prefix + "/topic-contract/versions", json=command)
    assert failed.status_code == 422 and failed.json()["detail"]["code"] == "fixture_atomic_failure"
    assert service.current_contract()["version_id"] == contract["version_id"]
    assert read_mandate(db.conn)["version_id"] == old_mandate["version_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_contracts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_commands WHERE kind='research_mandate'")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='workbench_contract_saved'")["n"] == 0
    assert not db.fetchone("SELECT 1 FROM research_commands WHERE idempotency_key='workbench-contract:atomic-contract-edit'")


def test_snapshot_human_actions_use_qualification_and_real_http_resume_support(research):
    db, service, contract = research
    candidate = service.create_version(idea_request(contract))
    approve(db, service, candidate)
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit({"kind": "p2"}, idempotency_key="standalone-cli", source="cli", actor="fixture",
                               budget_microusd=100, config={"mode": "fake"})
    client, prefix = client_for(db.path.parent)
    before = dump(db.path)
    state = client.get(prefix + "/workbench-state")
    assert state.status_code == 200, state.text
    value = state.json()
    detail = client.get(prefix + '/versions/' + candidate['version_id']).json()
    promote = next(item for item in detail["ui_actions"] if item["action"] == "promote")
    assert promote["enabled"] and promote["refs"]["candidate_version_id"] == candidate["version_id"]
    resume = next(item for item in value["ui_actions"] if item["action"] == "resume")
    assert not resume["enabled"] and resume["reason"] == "cli_resume_required"
    assert resume["refs"]["execution_id"] == execution["execution_id"]
    assert value['schema_version'] == 'workbench/v2'
    assert any(item['action'] == 'promote' for item in client.get(prefix + "/research-state").json()["ui_actions"])
    packet = client.get(prefix + "/versions/" + candidate["version_id"] + "/review-packet").json()
    assert packet["target"]["version_id"] == candidate["version_id"]
    assert dump(db.path) == before


def test_version_and_question_evidence_filters_use_explicit_version_bindings(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    client, prefix = client_for(db.path.parent)
    found = client.get(prefix + "/evidence-browser", params={"version_id": version["version_id"], "rq_id": "rq-1"})
    assert found.status_code == 200, found.text
    assert {item["evidence_id"] for item in found.json()["items"]} == {"e1", "e2"}
    assert client.get(prefix + "/evidence-browser", params={"rq_id": "rq-2"}).json()["items"] == []
    assert client.get(prefix + "/evidence-browser", params={"rq_id": "outside-scope"}).status_code == 422


def test_review_execution_profile_is_explicit_and_generic_submit_strips_selector(research, tmp_path):
    from edara.framework.ui.profiles import ProfileStore
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    client, prefix = client_for(db.path.parent)
    store = ProfileStore(tmp_path / "profile-data")
    saved = store.save_execution("fixture-review", {"mode": "fake", "roles": {}}, expected_version=None,
                                 idempotency_key="fixture-review-profile")
    client.app.state.profile_store = store
    request = {"version_id": version["version_id"], "expected_head": version["version_id"],
               "expected_topic_contract_version": contract["version_id"], "idempotency_key": "chosen-review",
               "mode": "live", "budget_microusd": 1000, "execution_context": {"source": "human", "actor": "fixture-user"}}
    mismatch = client.post(prefix + "/reviews", params={"execution_profile_version": saved["version_id"]}, json=request)
    assert mismatch.status_code == 422 and mismatch.json()["detail"]["code"] == "profile_mode_mismatch"
    generic = client.post(prefix + "/executions", json={"kind": "research_review",
        "parameters": {**request, "mode": "fake", "execution_profile_version": saved["version_id"]}})
    assert generic.status_code == 202, generic.text
    receipt = generic.json()
    execution = RuntimeService(db.conn).get_execution(receipt["execution_id"])
    assert execution["config"]["execution_profile_version"] == saved["version_id"]
    assert "execution_profile_version" not in execution["command"]["request"]
    workers = client.app.state.research_review_workers
    with workers._lock:
        pending = list(workers._threads.values())
    for worker in pending:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert not db.fetchone("SELECT 1 FROM execution_operations WHERE provider='live'")


def test_historical_reviews_use_exact_versions_without_granting_current_qualification(research):
    db, service, contract = research
    original = service.create_version(idea_request(contract))
    approve(db, service, original)
    revised = service.create_version(idea_request(contract, head=original["version_id"], key="revised-reviewed-version",
        payload={**original["payload"], "prediction": "A different prospective condition changes the contrast."}))
    approve(db, service, revised, overrides={"rq:rq-1": "partial"})
    client, prefix = client_for(db.path.parent)
    before = dump(db.path)
    previous = client.get(prefix + "/versions/" + original["version_id"] + "/reviews")
    current = client.get(prefix + "/versions/" + revised["version_id"] + "/reviews")
    assert previous.status_code == current.status_code == 200
    assert previous.json()["current_eligibility"]["qualification"] == "stale"
    assert current.json()["current_eligibility"]["qualification"] == "ineligible"
    old_bundles, new_bundles = previous.json()["bundles"], current.json()["bundles"]
    assert len(old_bundles) == len(new_bundles) == 1
    assert old_bundles[0]["binding"]["version_id"] == original["version_id"]
    assert new_bundles[0]["binding"]["version_id"] == revised["version_id"]
    assert old_bundles[0]["packet"]["target"]["payload"]["prediction"] == original["payload"]["prediction"]
    assert old_bundles[0]["bundle_id"] != new_bundles[0]["bundle_id"]
    assert len(old_bundles[0]["attempts"]) == len(new_bundles[0]["attempts"]) == 3
    assert client.get(prefix + "/versions/unknown/reviews").status_code == 404
    assert dump(db.path) == before


def source_workspace(tmp_path):
    workspace = tmp_path / "sources"
    (workspace / "blobs").mkdir(parents=True)
    raw = b"%PDF-1.4\nfixture source bytes\n%%EOF"
    raw_hash = hashlib.sha256(raw).hexdigest()
    blob = workspace / "blobs" / (raw_hash + ".pdf")
    blob.write_bytes(raw)
    text, cited = "前文😀。证据🐼文本。后文𠮷。", "证据🐼文本。"
    start = text.index(cited)
    db = Database(workspace / "research.db")
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", ("p", "中文来源", str(blob), raw_hash, blob.name, "fake", "parsed", now()))
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                     ("s", "p", 1, "正文", text, hashlib.sha256(text.encode()).hexdigest(), now()))
        for identity, kind, value, offset, status in (("e1", "atom", cited, start, "admitted"),
                                                    ("e2", "statement", "后文𠮷。", text.index("后文"), "admitted"),
                                                    ("e3", "statement", "不存在的引文", None, "rejected")):
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (identity, "p", "s", kind, value, "{}", value, offset, offset + len(value) if offset is not None else None,
                          status, "accepted" if status == "admitted" else "rejected", now()))
        conn.execute("INSERT INTO relations(relation_id,paper_id,atom_id,statement_id,relation,reason,conditions,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     ("r", "p", "e1", "e2", "supports", "Fixture relation", "[]", "admitted", now()))
    db.close()
    return workspace, blob, raw, text, cited


def test_unicode_evidence_location_and_verified_source_bytes_are_read_only(tmp_path):
    workspace, blob, raw, text, cited = source_workspace(tmp_path)
    client, prefix = client_for(workspace)
    before = dump(workspace / "research.db")
    located = client.get(prefix + "/evidence/e1")
    assert located.status_code == 200, located.text
    location = located.json()["location"]
    assert location["located"] and location["offset_unit"] == "unicode_codepoint"
    assert location["before"] + location["quote"] + location["after"] == text
    assert location["quote"] == cited and location["before"] == "前文😀。"
    section = client.get(prefix + "/sources/p/sections/s")
    assert section.status_code == 200 and section.json()["section"]["text"] == text
    source = client.get(prefix + "/sources/p/content", params={"path": "unregistered-secret.txt"})
    assert source.status_code == 200 and source.content == raw
    assert source.headers["content-type"] == "application/pdf"
    assert client.get(prefix + "/sources/unknown/content").status_code == 404
    assert not client.get(prefix + "/evidence/e3").json()["location"]["located"]
    assert dump(workspace / "research.db") == before
    blob.write_bytes(b"changed after registration")
    failed = client.get(prefix + "/sources/p/content")
    assert failed.status_code == 422 and failed.json()["detail"]["code"] == "source_hash_mismatch"


def test_evidence_pagination_filter_binding_and_source_hash_failures(tmp_path):
    workspace, _, _, _, _ = source_workspace(tmp_path)
    client, prefix = client_for(workspace)
    first = client.get(prefix + "/evidence-browser", params={"status": "admitted", "limit": 1}).json()
    assert first["total"] == 2 and first["next_cursor"]
    second = client.get(prefix + "/evidence-browser", params={"status": "admitted", "limit": 1, "cursor": first["next_cursor"]}).json()
    assert {first["items"][0]["evidence_id"], second["items"][0]["evidence_id"]} == {"e1", "e2"}
    assert second["next_cursor"] is None
    wrong = client.get(prefix + "/evidence-browser", params={"status": "rejected", "cursor": first["next_cursor"]})
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "invalid_cursor"
    assert [item["evidence_id"] for item in client.get(prefix + "/evidence-browser", params={"q": "🐼"}).json()["items"]] == ["e1"]
    assert client.get(prefix + "/evidence-browser", params={"relation": "supports"}).json()["total"] == 2
    with sqlite3.connect(workspace / "research.db") as conn:
        conn.execute("UPDATE sections SET text='被替换的正文' WHERE section_id='s'")
        conn.commit()
    assert client.get(prefix + "/evidence/e1").json()["location"]["reason"] == "section_hash_mismatch"
    assert client.get(prefix + "/sources/p/sections/s").status_code == 422
