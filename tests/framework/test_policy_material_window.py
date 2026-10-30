"""Material-window ageing and detail recovery over saved SQLite records."""
from __future__ import annotations

import json

import pytest

from edara.framework.execution.service import RuntimeService
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.research_observation import _material_views, detail, material_page, snapshot
from edara.framework.policy.science import PolicyScienceService
from edara.framework.scout.db import ensure_schema as ensure_scout
from tests.framework.test_research_versions import research, idea_request


def _seed(db, *, hits=80, sources=25, evidence=0):
    ensure_schema(db)
    ensure_scout(db)
    RuntimeService(db.conn).initialize()
    for number in range(sources):
        db.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                   (f"source-{number:03}", f"Source {number}", "fixture", f"raw-{number}", "fixture", "fake", "parsed", "same-stamp"))
    for number in range(hits):
        db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,relevance,dedupe_key,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"hit-{number:03}", "", "fixture", str(number), f"Source {number}", "Fixture", "2026",
                   "", "Recorded metadata", "reference", hits - number, f"key-{number}", "same-stamp"))
    for number in range(evidence):
        db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)", (f"e-{number:03}", "p", "s", "atom", "A bounded effect was observed.", "{}",
                   "Observed a bounded effect.", "admitted", "accepted_with_limits", "same-stamp"))
    db.conn.commit()


def _action(db, number, result=None):
    action = "inspect" if result is not None else "seek_evidence"
    parent = f"action-{number}"
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (parent, "policy", "policy_" + action, "policy_dispatch", "done", json.dumps({"decision": {"action": action}}),
                json.dumps(result or {"status": "done"}), "same-stamp"))
    if result is not None:
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,parent_job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                   (f"inspect-{number}", "policy", "policy_inspect", "policy_actions", "done", "{}", json.dumps(result), parent, "same-stamp"))
    db.conn.commit()


def test_retained_material_order_survives_process_restart(research):
    import os
    import subprocess
    import sys
    db, _, _ = research
    _seed(db, hits=0, sources=0, evidence=80)
    script = '''import json,sqlite3,sys
from edara.framework.policy.research_observation import _material_views
c=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON')
v,_=_material_views(c,protected={'evidence_refs':['e-%03d'%i for i in range(20)]})
print(json.dumps([e['evidence_id'] for e in v['evidence']]))
assert c.total_changes==0
'''
    values = [json.loads(subprocess.check_output([sys.executable, '-B', '-c', script, str(db.path)],
        text=True, env={**os.environ, 'PYTHONHASHSEED': seed})) for seed in ('1', '2')]
    assert values[0] == values[1]
    assert values[0][:60] == [f'e-{i:03}' for i in reversed(range(20, 80))]
    assert set(values[0]) == {f'e-{i:03}' for i in range(80)}


def test_latest_page_replaces_prior_expansion_and_new_rows_mark_cursor_stale(research):
    db, _, _ = research
    _seed(db)
    first = material_page(db.conn, "literature_hits", cursor="16", limit=10)
    latest = material_page(db.conn, "literature_hits", cursor="40", limit=8)
    _action(db, 1, {"page": first})
    _action(db, 2, {"page": latest})
    before = db.fetchone("SELECT result FROM jobs WHERE job_id='inspect-2'")["result"]
    visible, pages = _material_views(db.conn)
    identities = {item["hit_id"] for item in visible["literature_hits"]}
    assert len(identities) == 24
    assert {item["hit_id"] for item in latest["items"]} <= identities
    assert not {item["hit_id"] for item in first["items"]} & identities
    assert pages["literature_hits"]["cursor"] == "40"
    assert pages["literature_hits"]["previous_cursor"] == "32"
    assert pages["literature_hits"]["first_cursor"] == "0"
    assert pages["literature_hits"]["cursor_stale"] is False
    # Real registration order, not the relevance score or identifier spelling,
    # determines new default material. A new row changes offset provenance.
    db.execute("INSERT INTO scout_hits SELECT 'newest',query_id,source,'latest',title,authors,year,url,abstract,status,-1,"
               "admitted_paper_id,admission_status,pdf_path,'latest-key',created_at FROM scout_hits WHERE hit_id='hit-000'")
    db.conn.commit()
    visible, pages = _material_views(db.conn)
    assert visible["literature_hits"][0]["hit_id"] == "newest"
    assert pages["literature_hits"]["cursor_stale"] is True
    assert pages["literature_hits"]["omitted"] == 81 - len(visible["literature_hits"])
    assert db.fetchone("SELECT result FROM jobs WHERE job_id='inspect-2'")["result"] == before
    assert material_page(db.conn, "literature_hits", cursor="40", limit=8)["page_hash"] != latest["page_hash"]


def test_inspections_age_by_research_actions_and_exact_recent_sources_remain_selectable(research):
    db, _, _ = research
    _seed(db)
    _action(db, 1, {"source": {"paper_id": "p"}})
    _action(db, 2, {"search_job_id": "query-old", "inspected_source_ids": ["hit-000", "hit-001"]})
    for number in range(3, 7):
        _action(db, number)
    views, _ = _material_views(db.conn)
    assert {"hit-000", "hit-001"} <= {item["hit_id"] for item in views["literature_hits"]}
    assert "p" not in {item["paper_id"] for item in views["sources"]}
    original = [dict(item) for item in db.fetchall("SELECT * FROM jobs WHERE kind='policy_inspect' ORDER BY job_id")]
    _action(db, 7)
    views, _ = _material_views(db.conn)
    assert not {"hit-000", "hit-001"} & {item["hit_id"] for item in views["literature_hits"]}
    assert [dict(item) for item in db.fetchall("SELECT * FROM jobs WHERE kind='policy_inspect' ORDER BY job_id")] == original


def test_current_and_unresolved_explicit_materials_survive_window_without_changing_scientific_cas(research):
    db, service, contract = research
    _seed(db, evidence=80)
    version = service.create_version(idea_request(contract))
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    science.register_problem(science.family_for(version["version_id"]), {
        "criterion": "bounded-question", "stage": "idea", "required_action": "assess_evidence", "evidence_refs": ["e-001"]})
    pending = {"action": "admit_evidence", "target": "hit-000", "evidence_refs": ["e-000"],
               "parameters": {"paper_id": "source-000"}}
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,created_at) "
               "VALUES(?,?,?,?,?,?,?,?,?)", ("pending-step", "fixture", 0, "pending", "saved", "admit_evidence", json.dumps(pending), "output_waiting", "same-stamp"))
    db.conn.commit()
    before = snapshot(db.conn)
    _action(db, 1, {"page": material_page(db.conn, "literature_hits", cursor="50", limit=10)})
    for number in range(2, 8):
        _action(db, number)
    after = snapshot(db.conn)
    assert {"e1", "e2", "e-000", "e-001"} <= {item["evidence_id"] for item in after["evidence"]}
    assert "hit-000" in {item["hit_id"] for item in after["literature_hits"]}
    assert {"p", "source-000"} <= {item["paper_id"] for item in after["source_states"]}
    assert len(after["evidence_bindings"]) == 82
    assert after["scientific_snapshot_token"] == before["scientific_snapshot_token"]
    assert after["research"]["artifacts"] == before["research"]["artifacts"]
    assert after["research_blockers"] == before["research_blockers"]


def test_history_pages_and_old_execution_detail_are_discoverable_and_query_only(research, monkeypatch):
    from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
    db, _, _ = research
    policy = ObservingPolicy(lambda view: decision_for(view, "inspect", target="e1", parameters={"identity": "e1"}))
    result, _ = run_policy(db, policy)
    runtime = RuntimeService(db.conn)
    old = runtime.get_execution(result["execution_id"])
    later = runtime.submit({"kind": "fixture"}, idempotency_key="later-history", source="test", actor="fixture",
                           budget_microusd=0, config={"mode": "fake"})
    runtime.finish(later["execution_id"], result={"status": "historical", "original_detail": "Retained full result"})
    expected = runtime.get_execution(later["execution_id"])
    before, schema = db.conn.total_changes, db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    monkeypatch.setattr(RuntimeService, "initialize", lambda *args: (_ for _ in ()).throw(AssertionError("Read APIs cannot initialize")))
    db.conn.execute("PRAGMA query_only=ON")
    with monkeypatch.context() as directory:
        directory.setattr(RuntimeService, "get_execution", lambda *args, **kw:
                          (_ for _ in ()).throw(AssertionError("Directory cannot load all execution diagnostics")))
        _, directory_pages = _material_views(db.conn)
    view = snapshot(db.conn)
    assert directory_pages["executions"]["collection_hash"] == view["pagination"]["executions"]["collection_hash"]
    assert view["material_window_version"] == "material-window/v1"
    assert {"outcomes", "executions"} <= set(view["pagination"])
    for name in ("outcomes", "executions"):
        page = view["pagination"][name]
        assert page["detail_ref"]["target"] == "collection:" + name and page["first_cursor"] == "0"
        assert page["omitted"] == page["total"] and page["visible"] == 0
    assert detail(db.conn, later["execution_id"]) == {"kind": "execution", "item": expected}
    assert detail(db.conn, old["execution_id"])["kind"] == "execution"
    executions = material_page(db.conn, "executions", limit=1)
    assert executions["items"][0]["execution_id"] == later["execution_id"] and executions["next_cursor"] == "1"
    outcomes = material_page(db.conn, "outcomes", limit=1)
    resolved = detail(db.conn, outcomes["items"][0]["step_id"])
    assert outcomes["total"] == 1 and resolved["kind"] == "policy_decision"
    assert resolved["outcome"] == outcomes["items"][0] and resolved["item"]["decision_json"]
    assert detail(db.conn, "p")["source_state"]["paper_id"] == "p"
    assert detail(db.conn, "collection:executions")["item"]["total"] == view["pagination"]["executions"]["total"]
    assert db.conn.total_changes == before
    assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
    db.conn.execute("PRAGMA query_only=OFF")


@pytest.mark.parametrize("scoped,identity", [(False, None), (True, "round-a"), (True, "round-b"), (True, None)])
def test_execution_directory_matches_full_pages_in_active_and_historical_scopes(research, monkeypatch, scoped, identity):
    from edara.framework.policy import research_rounds
    from edara.framework.policy.research_observation import _collection_identities
    db, _, _ = research
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    for number, scope in enumerate((None, "round-a", "round-b", "round-a")):
        runtime.submit({"kind": "fixture"}, idempotency_key=f"directory-{number}", source="test", actor="fixture",
                       budget_microusd=0, config={"mode": "fake", **({"round_id": scope} if scope else {})})
    if scoped:
        monkeypatch.setattr(research_rounds, "active_id", lambda conn: "round-a")
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    with research_rounds.historical_scope(db.conn, identity):
        page = material_page(db.conn, "executions")
        monkeypatch.setattr(RuntimeService, "get_execution", lambda *args, **kw:
                            (_ for _ in ()).throw(AssertionError("Directory requires only identity and scope")))
        assert _collection_identities(db.conn, "executions") == [item["execution_id"] for item in page["items"]]
    assert db.conn.total_changes == before
    db.conn.execute("PRAGMA query_only=OFF")


def test_orphan_outcome_and_missing_execution_detail_do_not_initialize_legacy_state(research, monkeypatch):
    from edara.framework.research.store import has_table
    db, _, _ = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    orphan = {"step_id": "orphan-outcome", "result": {"status": "historical"}}
    db.execute("INSERT INTO policy_science_outcomes VALUES(?,?,?,?)", (orphan["step_id"], "orphan-admission", json.dumps(orphan), "same-stamp"))
    db.conn.commit()
    before = db.conn.total_changes
    schema = db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    monkeypatch.setattr(RuntimeService, "initialize", lambda *args: (_ for _ in ()).throw(AssertionError("No implicit migration")))
    db.conn.execute("PRAGMA query_only=ON")
    assert detail(db.conn, "orphan-outcome") == {"kind": "research_outcome", "item": orphan}
    assert detail(db.conn, "missing-execution") == {"kind": "unknown", "item": None}
    assert db.conn.total_changes == before
    assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
    assert not has_table(db.conn, "execution_state")
    db.conn.execute("PRAGMA query_only=OFF")


def test_failed_policy_step_history_retains_original_audit_and_is_query_only(research):
    db, _, _ = research
    ensure_schema(db)
    original = {"decision": {"action": "admit_evidence", "target": "original-source"},
                "audit": {"verdict": "reject", "reason": "Original independent reasoning"},
                "result": {"status": "failed", "code": "original-contract-error"}}
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,"
               "decision_json,audit_json,result_json,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("old-failed-step", "old-run", 0, "old-key", "frozen-observation", "admit_evidence",
                json.dumps(original["decision"]), json.dumps(original["audit"]), json.dumps(original["result"]),
                "audit_failed", "Original audit failure", "old-stamp"))
    db.conn.commit()
    saved = dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id='old-failed-step'"))
    before = db.conn.total_changes
    schema = db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    db.conn.execute("PRAGMA query_only=ON")
    _, pages = _material_views(db.conn)
    assert pages["policy_steps"]["detail_ref"]["target"] == "collection:policy_steps"
    assert pages["policy_steps"]["total"] == pages["policy_steps"]["omitted"] == 1
    assert pages["policy_steps"]["visible"] == 0
    assert material_page(db.conn, "policy_steps", limit=1)["items"] == [saved]
    assert detail(db.conn, "collection:policy_steps")["item"]["items"] == [saved]
    assert json.loads(saved["audit_json"]) == original["audit"]
    assert db.conn.total_changes == before
    assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
    db.conn.execute("PRAGMA query_only=OFF")
