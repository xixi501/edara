"""Phase 3 M3.1 schema convergence budget, immutability triggers, and 32-table workflow checks."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService, ensure_schema as ensure_ops
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, initialize as ensure_r2
from edara.framework.experiments import bindings as exp_bindings, store as exp_store
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.resources import ResourceService
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.tree_engine import TreePipelineEngine
from edara.framework.policy.tree_store import ensure_tree_schema
from edara.framework.providers.live import prepare_call
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, PromotionRequest, ReviewRequest, VersionRequest
from edara.framework.research.reviews import ensure_schema as ensure_reviews, run_bundle
from edara.framework.research.service import ResearchService
from edara.framework.research.store import ensure_schema as ensure_r1
from edara.framework.scout.db import ensure_schema as ensure_scout

EXPECTED_32_TABLES = frozenset({
    # L1/L2 (7)
    "meta", "papers", "sections", "evidence", "relations", "jobs", "events",
    # Scout (2)
    "scout_queries", "scout_hits",
    # R1 (9)
    "research_contracts", "research_heads", "research_versions",
    "research_selection", "research_promotions", "research_commands", "research_rollbacks",
    "research_review_bundles", "research_review_attempts",
    # R2 (9)
    "execution_state", "execution_commands", "execution_scopes",
    "execution_grants", "execution_owner", "execution_control_events",
    "execution_operations", "execution_attempts", "execution_raw_responses",
    # Tree (3)
    "research_tree_branches", "research_tree_checkpoints", "reopen_triggers",
    # Experiments (2)
    "experiment_facts", "experiment_resources",
})

IMMUTABLE_TABLES = (
    # L1/L2
    ("events", "paper_id", "'mutated'"),
    # Experiments
    ("experiment_facts", "fact_kind", "'mutated'"),
    ("experiment_resources", "payload_json", "'{}'"),
    # R1
    ("research_contracts", "content_hash", "'mutated'"),
    ("research_versions", "content_hash", "'mutated'"),
    ("research_promotions", "receipt_json", "'{}'"),
    ("research_commands", "result_json", "'{}'"),
    ("research_rollbacks", "receipt_json", "'{}'"),
    # R2
    ("execution_commands", "result_json", "'{}'"),
    ("execution_grants", "reason", "'mutated'"),
    ("execution_control_events", "reason", "'mutated'"),
    ("execution_operations", "work_key", "'mutated'"),
    ("execution_raw_responses", "raw_json", "'{}'"),
    # Tree
    ("research_tree_branches", "lineage_id", "'mutated'"),
    ("research_tree_checkpoints", "stage_dependency_digest", "'mutated'"),
    ("reopen_triggers", "actor", "'mutated'"),
)


def _physical_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def _init_all_32_tables(db_path: Path, root: Path) -> Database:
    db = Database(db_path)
    ensure_scout(db)
    ensure_r1(db.conn)
    ensure_reviews(db.conn)
    ensure_r2(db.conn)
    ensure_ops(db.conn)
    ensure_tree_schema(db.conn)
    exp_store.initialize(db.conn)
    ResourceService(db.conn, root).initialize()
    return db


def _profile() -> ModelProfile:
    return ModelProfile(
        profile_id="schema-budget-profile",
        account_id="acct-budget",
        rate_group="default",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        credential_env="DEEPSEEK_API_KEY",
        context_window=128000,
        max_output_tokens=4096,
        context_margin=2048,
        capability_source="fixture",
        capability_verified=True,
        capability_basis="endpoint",
        model_family="deepseek",
        pricing=PriceProfile(
            version="fixture",
            input_microusd_per_million=300000,
            output_microusd_per_million=1200000,
            cached_input_microusd_per_million=6000,
            source_url="https://example.invalid/pricing",
            checked_on="2026-10-20",
            verified=True,
        ),
        parameters={},
    )


def test_fresh_32_table_schema_budget(tmp_path: Path):
    assert len(EXPECTED_32_TABLES) == 32
    db = _init_all_32_tables(tmp_path / "full" / "research.db", tmp_path / "full")
    try:
        tables = _physical_tables(db.conn)
        assert len(tables) == 32, f"Expected 32 tables, got {len(tables)}: {sorted(tables)}"
        assert tables == EXPECTED_32_TABLES
    finally:
        db.close()

    # bootstrap + TreePipelineEngine must stay strictly within the 32-table budget
    class _Stub:
        def __init__(self, db_obj, value):
            self.db = db_obj
            self.value = value

        def complete_json(self, system, user, *, job_id="", kind=""):
            return self.value

    plan = {
        "topic": "Bounded sparse routing budget study",
        "scope": "Controlled empirical comparison.",
        "research_questions": ["Does dynamic gating reduce variance?"],
        "scope_question_indices": [1],
        "required_question_indices_by_stage": {"idea": [1], "method": [1], "proposal": [1]},
        "query_directions": [{"name": "core", "queries": ["sparse routing"]}],
        "inclusion": ["controlled experiment"],
        "exclusion": ["opinion"],
        "min_papers": 2,
        "max_papers": 4,
    }
    boot = bootstrap(
        tmp_path / "boot",
        "Bounded sparse routing budget study",
        planner_factory=lambda _db, _b: _Stub(_db, plan),
        audit_factory=lambda _db, _b: _Stub(_db, {"verdict": "approve", "reason": "Faithful plan."}),
    )
    boot_ws = Path(boot["workspace"])
    with sqlite3.connect(boot_ws / "research.db") as conn:
        boot_tables = _physical_tables(conn)
        assert len(boot_tables) <= 32
        assert boot_tables <= EXPECTED_32_TABLES

    engine = TreePipelineEngine(boot_ws, config={"execution_profile": "linear_fast"})
    try:
        eng_tables = _physical_tables(engine.conn)
        assert len(eng_tables) == 32
        assert eng_tables == EXPECTED_32_TABLES
    finally:
        engine.close()


def test_immutable_tables_reject_update_and_delete(tmp_path: Path):
    db = _init_all_32_tables(tmp_path / "imm" / "research.db", tmp_path / "imm")
    stamp = now()
    try:
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("j1", "p1", "policy", "policy", "running", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO execution_state(execution_id,source,actor,config_json,config_sha256,created_at) VALUES(?,?,?,?,?,?)",
                ("j1", "test", "tester", "{}", "0" * 64, stamp),
            )
            conn.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                ("p1", "test_event", "ref1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO experiment_facts(id,fact_kind,plan_version_id,job_id,payload_json,created_at) VALUES(?,?,?,?,?,?)",
                ("ef1", "environments", "pv1", "j1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO experiment_resources(resource_id,payload_json,created_at) VALUES(?,?,?)",
                ("er1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO research_contracts(version_id,content_hash,payload_json,created_at) VALUES(?,?,?,?)",
                ("rc1", "h1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO research_versions(version_id,artifact_id,kind,revision_number,parent_version_id,lineage_id,"
                "content_hash,canonicalization_version,topic_contract_version,payload_json,dependencies_json,"
                "evidence_json,materials_json,requirements_json,provenance_json,job_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("rv1", "art1", "idea", 1, None, "lin1", "h1", "c1", "rc1", "{}", "[]", "[]", "[]", "{}", "{}", "j1", stamp),
            )
            conn.execute(
                "INSERT INTO research_promotions(decision_id,version_id,selection_revision,job_id,receipt_json,created_at) VALUES(?,?,?,?,?,?)",
                ("rp1", "rv1", 1, "j1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("rcmd1", "h1", "test", "j1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO research_rollbacks(decision_id,selection_revision,target_version_id,job_id,receipt_json,created_at) VALUES(?,?,?,?,?,?)",
                ("rrb1", 2, "rv1", "j1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("ecmd1", "h1", "test", "j1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO execution_grants(grant_id,scope_id,amount_microusd,actor,reason,opening_json,created_at) VALUES(?,?,?,?,?,?,?)",
                ("eg1", "topic", 100, "tester", "init", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)",
                ("j1", 1, "pause", "init", stamp),
            )
            conn.execute(
                "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,request_hash,"
                "request_json,prepared_json,profile_json,recovery_policy_json,created_at,kind,provider,model) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("op1", "j1", "j1", "topic", "wk1", "h1", "{}", "{}", "{}", "{}", stamp, "test", "live", "m1"),
            )
            conn.execute(
                "INSERT INTO execution_raw_responses(raw_id,operation_id,attempt_number,raw_hash,raw_json,created_at) VALUES(?,?,?,?,?,?)",
                ("raw1", "op1", 1, "h1", "{}", stamp),
            )
            conn.execute(
                "INSERT INTO research_tree_branches(branch_id,execution_id,round_id,parent_branch_id,origin_checkpoint_id,"
                "origin_version_id,artifact_id,kind,lineage_id,fork_reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("br1", "j1", "default", None, None, None, "art1", "idea", "lin1", "initial", stamp),
            )
            conn.execute(
                "INSERT INTO reopen_triggers(trigger_id,execution_id,round_id,source_version_id,target_version_id,target_kind,"
                "trigger_kind,trigger_ref,source_sha256,affected_fields_json,failure_attribution,empirically_validated,"
                "payload_json,actor,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("tr1", "j1", "default", "rv1", "rv1", "idea", "review_finding", "ref1", "h1", "[]", None, 0, "{}", "tester", stamp),
            )
            conn.execute(
                "INSERT INTO research_tree_checkpoints(checkpoint_id,execution_id,round_id,branch_id,parent_checkpoint_id,"
                "stage,stage_status,version_id,evidence_bundle_sha256,stage_dependency_digest,reopen_trigger_id,"
                "world_state_summary_json,score_metrics_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("ck1", "j1", "default", "br1", None, "stage_3", "active", "rv1", None, "d1", "tr1", "{}", "{}", stamp),
            )

        assert len(IMMUTABLE_TABLES) == 16
        for table, col, val in IMMUTABLE_TABLES:
            with pytest.raises(sqlite3.IntegrityError):
                db.conn.execute(f"UPDATE {table} SET {col}={val}")
            db.conn.rollback()
            with pytest.raises(sqlite3.IntegrityError):
                db.conn.execute(f"DELETE FROM {table}")
            db.conn.rollback()
    finally:
        db.close()


def test_core_workflows_on_32_table_db_no_missing_tables(tmp_path: Path, monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app
    from tests.framework.test_tree_pipeline_engine import (
        CountingAdmissionRunner,
        CountingAuthorClient,
        CountingSearchClient,
        CountingVerifierClient,
        _cross_family_reviewers,
    )

    # 1. Bootstrap + TreePipelineEngine (linear_fast) on a fresh 32-table workspace
    class _BootStub:
        def __init__(self, db_obj, value):
            self.db = db_obj
            self.value = value

        def complete_json(self, system, user, *, job_id="", kind=""):
            return self.value

    plan = {
        "topic": "Adaptive sparse attention allocation",
        "scope": "Controlled comparative research scope.",
        "research_questions": [
            "Does adaptive allocation outperform fixed allocation?",
            "Under what context budget does the gain hold?",
        ],
        "scope_question_indices": [1, 2],
        "required_question_indices_by_stage": {"idea": [1], "method": [1], "proposal": [1]},
        "query_directions": [{"name": "primary", "queries": ["adaptive routing allocation"]}],
        "inclusion": ["controlled empirical studies"],
        "exclusion": ["non-empirical opinion pieces"],
        "min_papers": 4,
        "max_papers": 5,
    }
    boot = bootstrap(
        tmp_path / "topics",
        "Adaptive sparse attention allocation",
        planner_factory=lambda _db, _b: _BootStub(_db, plan),
        audit_factory=lambda _db, _b: _BootStub(_db, {"verdict": "approve", "reason": "Aligned."}),
    )
    ws = Path(boot["workspace"])

    author = CountingAuthorClient()
    search_client = CountingSearchClient()
    verifier_client = CountingVerifierClient()
    db_eng = Database(ws / "research.db")
    try:
        admission_runner = CountingAdmissionRunner(db_eng)
        review_calls: list[int] = []
        reviewers = _cross_family_reviewers(db_eng, review_calls)
        engine = TreePipelineEngine(
            ws,
            db=db_eng,
            mode="fake",
            budget_microusd=100_000,
            config={
                "topic": "Adaptive sparse attention allocation",
                "execution_profile": "linear_fast",
                "authorization_scope": "research_plan",
                "min_papers": 4,
                "max_papers": 5,
                "initial_ideas": 4,
                "enable_evolution": True,
                "research_tree": {
                    "execution_profile": "linear_fast",
                    "completion_target": "proposal_reviewed",
                },
            },
            search_client=search_client,
            admission_runner=admission_runner,
            verifier_client=verifier_client,
            fast_extract_client=author,
            author_client=author,
            reviewers=reviewers,
        )
        result = engine.run(idempotency_key="schema-budget-e2e-1")
        assert result["status"] in {"completed", "proposal_reviewed", "plan_reviewed", "plan_delivered", "done"}
        assert _physical_tables(engine.conn) == EXPECTED_32_TABLES
    finally:
        db_eng.close()

    # 2. ResearchService + OperationService + experiments/{store,resources,effects,bindings} on fresh 32-table DB
    ws2 = tmp_path / "core_ops"
    db = _init_all_32_tables(ws2 / "research.db", ws2)
    try:
        svc = ResearchService(db.conn)
        contract = svc.register_contract({
            "topic": "Controlled routing test",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does dynamic routing lower variance?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        })
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("p1", "Paper 1", "fixture", "rh1", "raw/p1", "fake", "parsed", stamp),
            )
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ("s1", "p1", 1, "Results", "Dynamic routing lowered variance.", "sh1", stamp),
            )
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("e1", "p1", "s1", "atom", "Dynamic routing lowered variance.", "{}", "Dynamic routing lowered variance.", "admitted", "accepted", stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (
                    "material:gap:g1",
                    digest({"gap_id": "g1"}),
                    "research_material",
                    "test",
                    canonical({
                        "material_kind": "gap",
                        "material_id": "g1",
                        "data": {
                            "gap_id": "g1",
                            "motif": "missing_bridge",
                            "claim": "Dynamic routing under variance has not been compared.",
                            "evidence_ids": ["e1"],
                            "mechanism_ids": [],
                            "conditions": [],
                            "reason": "Missing controlled comparison.",
                            "rq_ids": ["rq-1"],
                        },
                    }),
                    stamp,
                ),
            )

        idea = svc.create_version(VersionRequest(
            artifact_id="idea-1",
            kind="idea",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            idempotency_key="idea-1",
            reason="Initial idea",
            execution_context=ExecutionContext(source="test", actor="author"),
            payload={
                "title": "Dynamic Routing Variance Study",
                "gap_id": "g1",
                "operator": "measurement",
                "mechanism": "Measure output variance under dynamic routing.",
                "prediction": "Variance drops relative to static allocation.",
                "falsifier": "Variance does not decrease under matched budget.",
                "evidence_ids": ["e1"],
                "mechanism_ids": [],
                "rq_ids": ["rq-1"],
            },
        ))
        reviewers = fake_reviewers(db)
        policy = svc.review_policy(idea["version_id"], reviewers=[r.descriptor() for r in reviewers])
        bundle = svc.prepare_review(
            ReviewRequest(
                version_id=idea["version_id"],
                expected_head=idea["version_id"],
                expected_topic_contract_version=contract["version_id"],
                idempotency_key="rev-1",
                mode="fake",
                execution_context=ExecutionContext(source="test", actor="operator"),
            ),
            policy,
        )
        run_bundle(db, bundle["bundle_id"], reviewers)
        elig = svc.eligibility(idea["version_id"])
        assert elig["qualification"] == "eligible"
        svc.promote(PromotionRequest(
            candidate_version_id=idea["version_id"],
            expected_candidate_head=idea["version_id"],
            expected_topic_contract_version=contract["version_id"],
            expected_selection_revision=0,
            review_bundle_id=elig["review_bundle_id"],
            binding_fingerprint=elig["binding_fingerprint"],
            idempotency_key="prom-1",
            reason="Promote eligible idea",
            comparison_refs=(idea["version_id"],),
            execution_context=ExecutionContext(source="test", actor="selector"),
        ))
        rb = svc.preview_rollback({
            "target_version_id": None,
            "expected_selection_revision": 1,
            "expected_topic_contract_version": contract["version_id"],
            "reason": "Undo selection on 32-table DB",
        })
        assert rb["applicable"]
        svc.apply_rollback({
            "preview": json.loads(json.dumps(rb)),
            "idempotency_key": "rb-1",
            "execution_context": {"source": "test", "actor": "tester"},
        })

        # OperationService + experiments/{store,resources,effects,bindings}
        monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-budget-key")
        profile = _profile()
        import hashlib
        src_file = ws2 / "seed_data.txt"
        src_file.write_text("fixture", encoding="utf-8")
        src_sha = hashlib.sha256(src_file.read_bytes()).hexdigest()
        grant_cfg = {
            "resource_grants": [{
                "kind": "local",
                "path": str(src_file.resolve()),
                "sha256": src_sha,
                "visibility": "executor",
                "license_basis": "mit",
                "expires_at": "2099-01-01T00:00:00+00:00",
            }]
        }
        with execution_scope(db, kind="experiment", budget_microusd=10_000, config=grant_cfg) as exec_rec:
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("op-job", "exp", "model", "test", "running", "{}", stamp),
            )
            db.conn.commit()
            with job_scope(db, "op-job"):
                ops = OperationService(db.conn)
                prepared = prepare_call(profile, [SystemMessage(content="sys"), HumanMessage(content="usr")], [], output_limit=256)
                ops.prepare(
                    "op-budget-1",
                    job_id="op-job",
                    kind="atomize",
                    profile=profile,
                    prepared=prepared,
                    request={"system": "sys", "user": "usr", "prepared": prepared.model_dump(mode="json")},
                )
                ops.claim("op-budget-1")
                raw = RawModelResponse(
                    status_code=200,
                    headers={},
                    request_fingerprint=prepared.request_fingerprint,
                    body_base64="eyJjaG9pY2VzIjogW3sibWVzc2FnZSI6IHsiY29udGVudCI6ICJ7XCJvayI6IHRydWV9In19XX0=",
                )
                ops.capture_raw("op-budget-1", 1, raw)
                assert ops.get("op-budget-1")["kind"] == "atomize"

                fact = exp_store.put(db.conn, "environments", "plan-v1", "op-job", {"name": "local"})
                db.conn.commit()
                assert exp_store.values(db.conn, "environments", plan_version_id="plan-v1")[0]["id"] == fact["id"]

                exp_bindings.ResourceBindingService(db.conn).pin("op-job")
                rsvc = ResourceService(db.conn, ws2)
                res = rsvc.import_local("op-job", path=src_file, expected_sha256=src_sha)
                rsvc.revoke(res["resource_id"], job_id="op-job", reason="expired")
                assert len(rsvc.get(res["resource_id"])["revocations"]) == 1

                eff = EffectService(db.conn)
                eff.prepare("eff-1", job_id="op-job", kind="docker", request={"cmd": "echo"}, quote_microusd=10)
                eff.claim("eff-1")
                eff.capture("eff-1", {"status": "succeeded"}, cost_microusd=5)
        assert _physical_tables(db.conn) == EXPECTED_32_TABLES
    finally:
        db.close()

    # 3. ui/server TestClient on the 32-table TreePipelineEngine workspace
    app = create_app([ws])
    with TestClient(app) as client:
        runs = client.get("/api/runs").json()["runs"]
        assert len(runs) == 1
        run_id = runs[0]["run_id"]
        for suffix in (
            "",
            "/workbench-state",
            "/pipeline",
            "/evidence",
            "/ledger",
            "/research-tree",
            "/research-requests",
            "/reader-bundle",
            "/human-dossier?format=json",
        ):
            resp = client.get(f"/api/runs/{run_id}{suffix}")
            assert resp.status_code == 200, f"GET {suffix} failed: {resp.text}"
        retired_get = client.get(f"/api/runs/{run_id}/actions")
        assert retired_get.status_code == 410, retired_get.text
        retired_post = client.post(
            f"/api/runs/{run_id}/actions",
            json={"action": "annotate", "actor": "tester", "reason": "Verify retired 32-table UI action"},
        )
        assert retired_post.status_code == 410, retired_post.text

    with sqlite3.connect(ws / "research.db") as conn:
        assert _physical_tables(conn) == EXPECTED_32_TABLES


def test_zero_legacy_imports_in_src_framework():
    import ast

    src_root = Path(__file__).resolve().parents[2] / "src" / "edara" / "framework"
    assert src_root.is_dir()

    for retired_dir in ("p1b", "p2", "p3", "p4a", "p4b", "flow"):
        assert not (src_root / retired_dir).exists(), f"Retired directory still exists: {retired_dir}"
    assert not (src_root / "design" / "rubrics_data.py").exists()
    retired_policy = {
        "science", "science_models", "research_tree", "db", "budget",
        "budget_stage", "control", "lease", "state", "user_wait",
        "preparation_handoff", "problem_scope", "validation_checkpoints",
    }
    for mod in retired_policy:
        assert not (src_root / "policy" / f"{mod}.py").exists(), f"Retired policy module still exists: policy/{mod}.py"

    banned_roots = {"p1b", "p2", "p3", "p4a", "p4b", "flow"}
    violations: list[str] = []

    def _check_target(rel_path: str, pkg_parts: list[str], target: str, lineno: int) -> None:
        parts = target.split(".")
        if parts[0] in banned_roots:
            violations.append(f"{rel_path}:{lineno} imports {target}")
        elif len(parts) >= 2 and parts[0] == "design" and parts[1] == "rubrics_data":
            violations.append(f"{rel_path}:{lineno} imports {target}")
        elif len(parts) >= 2 and parts[0] == "policy" and parts[1] in retired_policy:
            violations.append(f"{rel_path}:{lineno} imports {target}")

    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root)
        rel_str = str(rel)
        pkg_parts = list(rel.parts[:-1])  # package path inside edara.framework
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=rel_str)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if name.startswith("edara.framework."):
                        _check_target(rel_str, pkg_parts, name[len("edara.framework."):], node.lineno)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level == 0:
                    if mod.startswith("edara.framework."):
                        sub = mod[len("edara.framework."):]
                        _check_target(rel_str, pkg_parts, sub, node.lineno)
                        for alias in node.names:
                            _check_target(rel_str, pkg_parts, f"{sub}.{alias.name}", node.lineno)
                    elif mod == "edara.framework":
                        for alias in node.names:
                            _check_target(rel_str, pkg_parts, alias.name, node.lineno)
                else:
                    up = node.level - 1
                    base = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                    base_mod = ".".join([*base, *([mod] if mod else [])])
                    if up <= len(pkg_parts):
                        if base_mod:
                            _check_target(rel_str, pkg_parts, base_mod, node.lineno)
                        for alias in node.names:
                            cand = f"{base_mod}.{alias.name}" if base_mod else alias.name
                            _check_target(rel_str, pkg_parts, cand, node.lineno)

    assert violations == [], f"Legacy imports remain in src/edara/framework: {violations}"
