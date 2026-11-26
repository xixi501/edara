"""Comprehensive read-only tests for storage/legacy_ro_adapter.py.

All fixtures build self-contained synthetic SQLite databases under ``tmp_path``;
no external data, snapshot, or staging directories are ever accessed.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService, PROCESSOR_VERSION
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.output_wire import (
    PROCESSING_VERSION as WIRE_PROCESSING_VERSION,
    channel_for,
    wire_messages,
    wire_parameters,
)
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.db import Database, now
from edara.framework.p1a.ingest import processing_workspace
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.research_rounds import FRESH_PROCESSING
from edara.framework.policy.tree_store import ensure_tree_schema
from edara.framework.providers.live import prepare_call
from edara.framework.research.policy import PLAN_POLICY
from edara.framework.research.service import ResearchService
from edara.framework.scout.db import ensure_schema as ensure_scout_schema
from edara.framework.storage import legacy_ro_adapter
from edara.framework.storage.legacy_ro_adapter import (
    COVERAGE_ERROR,
    FIELD,
    PLAN_DESIGN_PROCESSOR,
    PROTOCOL,
    SOURCE_POLICY_PROTOCOL,
    SOURCE_REVIEW_PROCESSOR,
    TOPIC_CORE_PROTOCOL,
    LegacyReadOnlyAdapter,
    carryover_preview,
    detect_schema_era,
    observation,
    plan_design_applicable,
    preview,
    preview_plan_design_recovery,
    preview_retained_liabilities,
    preview_source_review_recovery,
    reject_original_request,
    require_plan_design_interpretation,
    source_review_applicable,
    unresolved,
    validate_config,
    validated_operation_ids,
    verified_plan_design_output,
    verified_source_review_output,
)
from edara.framework.storage.readonly import open_readonly_sqlite


def _profile() -> ModelProfile:
    return ModelProfile(
        profile_id="ro-test-profile",
        account_id="test",
        rate_group="default",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        credential_env="DEEPSEEK_API_KEY",
        context_window=128000,
        max_output_tokens=8192,
        context_margin=4096,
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
        parameters={"thinking": {"type": "disabled"}},
    )


def _raw_http_response(
    prepared,
    *,
    status_code: int = 200,
    content_obj: dict | None = None,
    body_obj: dict | None = None,
    model: str = "deepseek-flash",
) -> RawModelResponse:
    if body_obj is None:
        body_obj = {
            "id": "chatcmpl-" + uuid.uuid4().hex[:8],
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": canonical(content_obj or {}),
                    },
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }
    return RawModelResponse(
        status_code=status_code,
        headers={},
        request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body_obj).encode("utf-8")).decode("ascii"),
    )


def _freeze_dir(dir_path: Path) -> None:
    for item in dir_path.iterdir():
        if item.is_file():
            os.chmod(item, 0o444)
    os.chmod(dir_path, 0o555)


def _unfreeze_dir(dir_path: Path) -> None:
    if dir_path.exists():
        os.chmod(dir_path, 0o755)
        for item in dir_path.iterdir():
            if item.is_file():
                os.chmod(item, 0o644)


def _setup_core_v2_db(ws: Path, *, wal: bool = False) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    db_path = ws / "research.db"
    db = Database(db_path)
    try:
        ensure_scout_schema(db)
        RuntimeService(db.conn).initialize()
        ResearchService(db.conn).initialize()
        ensure_tree_schema(db.conn)
        db.meta_set("schema_probe", "core_v2_ready")
    finally:
        db.close()
    if not wal:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.commit()
        finally:
            conn.close()
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
    return db_path


# ---------------------------------------------------------------------------
# 1. Read-Only Enforcement (Path | str, journal + active WAL, zero mutation)
# ---------------------------------------------------------------------------


def test_adapter_opens_path_and_str_strictly_readonly_without_sidecars_or_mtime_change(tmp_path: Path):
    ws = tmp_path / "journal_ro_ws"
    db_path = _setup_core_v2_db(ws, wal=False)
    assert not (ws / "research.db-wal").exists()
    assert not (ws / "research.db-shm").exists()

    _freeze_dir(ws)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_db_stat = (db_path.stat().st_size, db_path.stat().st_mtime_ns)

        for target in (db_path, str(db_path), ws, str(ws)):
            adapter = LegacyReadOnlyAdapter(target)
            assert adapter.schema_era() == "core_v2"
            summary = adapter.inspect_summary()
            assert summary["schema_era"] == "core_v2"
            assert summary["unresolved_operations"] == []
            assert "research_tree_branches" in summary["counts"]

            def _verify_ro(conn: sqlite3.Connection) -> None:
                assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
                with pytest.raises(sqlite3.OperationalError):
                    conn.execute("INSERT INTO meta(key, value) VALUES ('tamper', '1')")
                with pytest.raises(sqlite3.OperationalError):
                    conn.execute("CREATE TABLE tamper (x INTEGER)")

            adapter._run(_verify_ro)

        static_adapter = LegacyReadOnlyAdapter(db_path, readonly_static=True)
        assert static_adapter.schema_era() == "core_v2"

        assert not (ws / "research.db-wal").exists()
        assert not (ws / "research.db-shm").exists()
        assert ws.stat().st_mtime_ns == before_dir_mtime
        assert (db_path.stat().st_size, db_path.stat().st_mtime_ns) == before_db_stat
    finally:
        _unfreeze_dir(ws)


def test_adapter_reads_active_nonempty_wal_in_readonly_dir_with_zero_source_mutation(tmp_path: Path):
    seed_ws = tmp_path / "wal_seed_ws"
    seed_db_path = _setup_core_v2_db(seed_ws, wal=True)

    writer = Database(seed_db_path, initialize=False)
    ro_ws = tmp_path / "wal_frozen_ws"
    ro_ws.mkdir()
    try:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.meta_set("wal_frame_key", "wal_frame_value")
        wal_src = seed_ws / "research.db-wal"
        shm_src = seed_ws / "research.db-shm"
        assert wal_src.exists() and wal_src.stat().st_size > 0
        for src in (seed_db_path, wal_src, shm_src):
            if src.exists():
                (ro_ws / src.name).write_bytes(src.read_bytes())
    finally:
        writer.close()

    ro_db_path = ro_ws / "research.db"
    _freeze_dir(ro_ws)
    try:
        before_dir_mtime = ro_ws.stat().st_mtime_ns
        before_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(ro_ws.iterdir())
        }

        for target in (ro_db_path, str(ro_db_path), ro_ws, str(ro_ws)):
            adapter = LegacyReadOnlyAdapter(target)
            assert adapter.schema_era() == "core_v2"
            assert adapter.inspect_summary()["schema_era"] == "core_v2"

            def _check_wal_and_ro(conn: sqlite3.Connection) -> None:
                assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
                got = conn.execute("SELECT value FROM meta WHERE key='wal_frame_key'").fetchone()
                assert got is not None and got["value"] == "wal_frame_value"
                with pytest.raises(sqlite3.OperationalError):
                    conn.execute("UPDATE meta SET value='forged' WHERE key='wal_frame_key'")

            adapter._run(_check_wal_and_ro)

        assert ro_ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(ro_ws.iterdir())
        }
        assert after_stats == before_stats
    finally:
        _unfreeze_dir(ro_ws)


def test_adapter_accepts_existing_readonly_sqlite_connection(tmp_path: Path):
    ws = tmp_path / "conn_ws"
    db_path = _setup_core_v2_db(ws, wal=False)
    conn = open_readonly_sqlite(db_path)
    try:
        adapter = LegacyReadOnlyAdapter(conn)
        assert adapter.schema_era() == "core_v2"
        assert adapter.unresolved_operations() == []
        assert adapter.inspect_summary()["schema_era"] == "core_v2"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. Mutating Helpers Strictly Absent
# ---------------------------------------------------------------------------


def test_mutating_helpers_absent_from_module_and_adapter_and_no_write_sql():
    forbidden_attrs = (
        "apply_recovery",
        "apply_unstarted_replacement",
        "record_unstarted_replacement",
        "apply_local_recovery",
        "record_recovery",
    )
    for name in forbidden_attrs:
        assert not hasattr(legacy_ro_adapter, name), f"Unexpected mutating helper {name} on legacy_ro_adapter"
        assert not hasattr(LegacyReadOnlyAdapter, name), f"Unexpected mutating helper {name} on LegacyReadOnlyAdapter"

    source_path = Path(legacy_ro_adapter.__file__)
    source_text = source_path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source_text, filename=str(source_path))
    defined_fns = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for fn_name in defined_fns:
        assert not fn_name.startswith(("apply_", "record_")), f"Unexpected write function {fn_name}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            upper = node.value.strip().upper()
            for verb in ("INSERT INTO ", "UPDATE ", "DELETE FROM ", "DROP TABLE ", "ALTER TABLE ", "CREATE TABLE "):
                assert not upper.startswith(verb), f"Unexpected mutation SQL in legacy_ro_adapter: {node.value!r}"


# ---------------------------------------------------------------------------
# 3. detect_schema_era across core_v2, r1_policy_v1, legacy_p3, unknown
# ---------------------------------------------------------------------------


def _make_sqlite_with_ddl(path: Path, statements: tuple[str, ...]) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        for stmt in statements:
            conn.execute(stmt)
        conn.commit()
    finally:
        conn.close()
    return path


def test_detect_schema_era_classifies_all_eras_and_precedence(tmp_path: Path):
    # 1. core_v2 (via real full schema)
    core_db = _setup_core_v2_db(tmp_path / "era_core_full", wal=False)
    assert LegacyReadOnlyAdapter(core_db).schema_era() == "core_v2"

    # core_v2 via checkpoint table alone, taking precedence over r1_policy_v1 & legacy_p3
    core_min = _make_sqlite_with_ddl(
        tmp_path / "era_core_min.db",
        (
            "CREATE TABLE research_tree_checkpoints (checkpoint_id TEXT PRIMARY KEY)",
            "CREATE TABLE research_versions (version_id TEXT PRIMARY KEY)",
            "CREATE TABLE policy_runs (policy_run_id TEXT PRIMARY KEY)",
            "CREATE TABLE p3_proposals (proposal_id TEXT PRIMARY KEY)",
        ),
    )
    assert LegacyReadOnlyAdapter(core_min).schema_era() == "core_v2"

    # 2. r1_policy_v1 (research_versions + policy_* tables, plus fallback tables)
    for idx, policy_tbl in enumerate(
        ("policy_runs", "policy_steps", "policy_science_mandates", "policy_research_tree_versions")
    ):
        r1_db = _make_sqlite_with_ddl(
            tmp_path / f"era_r1_{idx}.db",
            (
                "CREATE TABLE research_versions (version_id TEXT PRIMARY KEY)",
                f"CREATE TABLE {policy_tbl} (id TEXT PRIMARY KEY)",
                "CREATE TABLE p3_proposals (proposal_id TEXT PRIMARY KEY)",
            ),
        )
        assert LegacyReadOnlyAdapter(r1_db).schema_era() == "r1_policy_v1"

    r1_fallback_rv = _make_sqlite_with_ddl(
        tmp_path / "era_r1_rv.db",
        ("CREATE TABLE research_versions (version_id TEXT PRIMARY KEY)",),
    )
    assert LegacyReadOnlyAdapter(r1_fallback_rv).schema_era() == "r1_policy_v1"

    r1_fallback_es = _make_sqlite_with_ddl(
        tmp_path / "era_r1_es.db",
        ("CREATE TABLE execution_state (execution_id TEXT PRIMARY KEY)",),
    )
    assert LegacyReadOnlyAdapter(r1_fallback_es).schema_era() == "r1_policy_v1"

    # 3. legacy_p3
    for idx, p3_tbl in enumerate(("p3_proposals", "p2_corpus", "p2_branches")):
        p3_db = _make_sqlite_with_ddl(
            tmp_path / f"era_p3_{idx}.db",
            (f"CREATE TABLE {p3_tbl} (id TEXT PRIMARY KEY)",),
        )
        adapter = LegacyReadOnlyAdapter(p3_db)
        assert adapter.schema_era() == "legacy_p3"
        summary = adapter.inspect_summary()
        assert summary["schema_era"] == "legacy_p3"
        if p3_tbl == "p3_proposals":
            assert summary["counts"]["p3_proposals"] == 0

    # 4. unknown
    unk_db = _make_sqlite_with_ddl(tmp_path / "era_unknown.db", ("CREATE TABLE unrelated (id TEXT PRIMARY KEY)",))
    with open_readonly_sqlite(unk_db) as conn:
        assert detect_schema_era(conn) == "unknown"


# ---------------------------------------------------------------------------
# 4. unresolved() & Retained-Liabilities Read-Only Previews
# ---------------------------------------------------------------------------


def _ensure_legacy_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS calls (
            call_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            request_sha256 TEXT,
            response_sha256 TEXT,
            phase TEXT NOT NULL,
            attempt INTEGER NOT NULL DEFAULT 0,
            cost_microusd INTEGER NOT NULL DEFAULT 0,
            held_microusd INTEGER NOT NULL DEFAULT 0,
            request_json TEXT,
            response_json TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS execution_processing (
            processing_id TEXT PRIMARY KEY,
            operation_id TEXT NOT NULL,
            raw_id TEXT NOT NULL,
            processor_version TEXT NOT NULL,
            status TEXT NOT NULL,
            result_json TEXT,
            error_code TEXT,
            error TEXT,
            created_at TEXT NOT NULL
        );
        """
    )


def test_unresolved_reports_attempts_and_legacy_calls_with_scoping_and_covered(tmp_path: Path):
    ws = tmp_path / "unresolved_ws"
    db_path = _setup_core_v2_db(ws, wal=False)
    db = Database(db_path, initialize=False)
    try:
        ops = OperationService(db.conn)
        ops.initialize()
        _ensure_legacy_tables(db.conn)
        stamp = now()
        profile_json = canonical(_profile().model_dump(mode="json"))
        req_json = canonical({"system": "s", "user": "u"})
        prep_json = canonical({"request_fingerprint": "a" * 64})
        rec_json = canonical({})
        for op_id, job_id, wk in (
            ("op-disp", "job-1", "wk-1"),
            ("op-notsent", "job-2", "wk-2"),
            ("op-superseded", "job-3", "wk-3"),
        ):
            db.execute(
                "INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (op_id, job_id, "atomize", "live", "deepseek-flash", None, None, "done", 1, 0, 0, req_json, None, None, stamp, stamp),
            )
            db.execute(
                "INSERT INTO execution_operations (operation_id, job_id, execution_id, action_scope_id, "
                "work_key, request_hash, request_json, prepared_json, profile_json, recovery_policy_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (op_id, job_id, "exec-1", "scope-1", wk, "b" * 64, req_json, prep_json, profile_json, rec_json, stamp),
            )
        for op_id, job_id, t_status, b_status, held in (
            ("op-disp", "job-1", "dispatching", "held", 100),
            ("op-notsent", "job-2", "not_sent", "released", 0),
            ("op-superseded", "job-3", "not_sent", "released", 0),
        ):
            db.execute(
                "INSERT INTO execution_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
                (op_id, 1, "exec-1", "scope-1", job_id, "{}", held, 0, held, t_status, b_status, stamp),
            )
        db.execute(
            "INSERT INTO execution_raw_responses VALUES (?,?,?,?,?,?)",
            ("raw-sup", "op-superseded", 2, "c" * 64, canonical({"status_code": 200}), stamp),
        )
        db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("call-unk", "job-1", "atomize", "live", "deepseek-flash", None, None, "unknown", 1, 0, 0, None, None, None, stamp, stamp),
        )
        db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("call-prep", "job-4", "atomize", "live", "deepseek-flash", None, None, "prepared", 0, 0, 0, None, None, None, stamp, stamp),
        )
        db.conn.commit()
    finally:
        db.close()

    with open_readonly_sqlite(db_path) as ro_conn:
        # Default excludes not_sent and prepared
        default_items = unresolved(ro_conn)
        assert {(r["code"], r["operation_id"]) for r in default_items} == {
            ("unresolved_operation", "op-disp"),
            ("unresolved_call", "call-unk"),
        }
        # include_not_sent includes op-notsent and call-prep, but NOT op-superseded (has later raw response)
        all_items = unresolved(ro_conn, include_not_sent=True)
        assert {(r["code"], r["operation_id"]) for r in all_items} == {
            ("unresolved_operation", "op-disp"),
            ("unresolved_operation", "op-notsent"),
            ("unresolved_call", "call-unk"),
            ("unresolved_call", "call-prep"),
        }
        # covered excludes op-disp
        assert {(r["code"], r["operation_id"]) for r in unresolved(ro_conn, covered={"op-disp"})} == {
            ("unresolved_call", "call-unk"),
        }
        # job_ids scoping (empty returns [], job-2 with include_not_sent returns op-notsent)
        assert unresolved(ro_conn, job_ids=[]) == []
        adapter = LegacyReadOnlyAdapter(db_path)
        scoped = adapter.unresolved_operations(include_not_sent=True, job_ids=["job-2"])
        assert [r["operation_id"] for r in scoped] == ["op-notsent"]


def _build_captured_context_rejection_db(ws: Path) -> dict:
    db_path = _setup_core_v2_db(ws, wal=False)
    db = Database(db_path, initialize=False)
    try:
        svc = ResearchService(db.conn)
        contract = svc.register_contract(
            {
                "topic": "Retained liability read-only preview probe",
                "rq_ids": ["rq-1"],
                "research_questions": ["Does the mechanism hold?"],
                "scope_rq_ids": ["rq-1"],
                "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
            }
        )
        profile = _profile()
        plan_cfg = {
            "mode": "fake",
            "authorization_scope": "research_plan",
            "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "plan_reviewed"},
            "profile": profile.model_dump(mode="json"),
        }
        op_id = "retained-op-" + uuid.uuid4().hex[:10]
        runtime = RuntimeService(db.conn)
        with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config=plan_cfg, budget_microusd=1_000_000) as exc:
            _ensure_mandate(db.conn, contract["version_id"])
            job = start_job(db, kind="policy", phase="policy", payload={"fixture": "oversized"})
            prepared = prepare_call(
                profile,
                [SystemMessage(content="Fixed system"), HumanMessage(content="Oversized input")],
                [],
                output_limit=4096,
            )
            request = {
                "system": "Fixed system",
                "user": "Oversized input",
                "prepared": prepared.model_dump(mode="json"),
            }
            ops = OperationService(db.conn)
            ops.initialize()
            ops.prepare(op_id, job_id=job, kind="policy_author_idea", profile=profile, prepared=prepared, request=request)
            ops.claim(op_id)
            err_body = {
                "error": {
                    "type": "invalid_request_error",
                    "code": "invalid_request_error",
                    "message": "This model's maximum context length is 100 tokens. However, you requested 200 tokens.",
                }
            }
            raw = _raw_http_response(prepared, status_code=400, body_obj=err_body)
            ops.capture_raw(op_id, 1, raw)
            with pytest.raises(FrameworkError):
                ops.process_saved(op_id)
            db.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (job,))
            db.conn.commit()
            runtime.finish(exc["execution_id"], "failed", error="Captured 400 context rejection")
            descriptor = legacy_ro_adapter.describe(db.conn, op_id)
        return {
            "db_path": db_path,
            "execution_id": exc["execution_id"],
            "operation_id": op_id,
            "descriptor": descriptor,
            "plan_cfg": plan_cfg,
            "work_key": ops.get(op_id)["work_key"],
            "request_fingerprint": prepared.request_fingerprint,
        }
    finally:
        db.close()


def test_preview_retained_liabilities_and_adapter_preview_zero_mutations(tmp_path: Path):
    assert preview is preview_retained_liabilities

    ws = tmp_path / "retained_ro_ws"
    info = _build_captured_context_rejection_db(ws)
    db_path = info["db_path"]

    auth_payload = {
        "protocol": PROTOCOL,
        "authorization_id": "auth-user-1",
        "authorization_sha256": "a" * 64,
        "topic_budget_limit_microusd": 1_000_000,
        "operations": [info["descriptor"]],
    }
    config = {
        **info["plan_cfg"],
        "engineering_predecessor_execution_id": info["execution_id"],
        FIELD: auth_payload,
    }
    assert validate_config(config) == auth_payload
    assert validate_config({}) is None

    _freeze_dir(ws)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}

        adapter = LegacyReadOnlyAdapter(db_path)
        res = adapter.preview_retained_liabilities(config)
        assert res["valid"] is True
        assert res["authorized_operation_ids"] == [info["operation_id"]]
        assert res["retained_hold_microusd"] == info["descriptor"]["held_microusd"] > 0
        assert res["blocking_reasons"] == []

        carry = adapter.carryover_preview(auth_payload, info["execution_id"])
        assert carry["authorized_operation_ids"] == [info["operation_id"]]
        assert carry["blocking_reasons"] == []
        assert info["execution_id"] in carry["origin_execution_ids"]

        with open_readonly_sqlite(db_path) as conn:
            obs = observation(conn, config)
            assert obs is not None
            assert obs["authorized_operation_ids"] == [info["operation_id"]]
            assert obs["original_request_replay_allowed"] is False
            assert validated_operation_ids(conn, config) == {info["operation_id"]}

            with pytest.raises(FrameworkError) as replay_err:
                reject_original_request(
                    conn,
                    config,
                    work_key=info["work_key"],
                    request_fingerprint=info["request_fingerprint"],
                    operation_id=info["operation_id"],
                )
            assert replay_err.value.code == "retained_rejection_replay_forbidden"

            # Tampered held_microusd / status / budget cap / missing authorization must fail preview
            tampered_hold = json.loads(json.dumps(config))
            tampered_hold[FIELD]["operations"][0]["held_microusd"] = 0
            assert preview_retained_liabilities(conn, tampered_hold)["valid"] is False

            tampered_cap = json.loads(json.dumps(config))
            tampered_cap[FIELD]["topic_budget_limit_microusd"] = 2_000_000
            assert preview_retained_liabilities(conn, tampered_cap)["valid"] is False

            no_auth = {**info["plan_cfg"], "engineering_predecessor_execution_id": info["execution_id"]}
            assert preview_retained_liabilities(conn, no_auth)["valid"] is False

        assert ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_dir(ws)


# ---------------------------------------------------------------------------
# 5. Plan Design Recovery Read-Only Preview & Verification
# ---------------------------------------------------------------------------


def _build_plan_design_recovery_db(ws: Path, *, with_saved_interpretation: bool = False) -> dict:
    db_path = _setup_core_v2_db(ws, wal=False)
    db = Database(db_path, initialize=False)
    try:
        stamp = now()
        svc = ResearchService(db.conn)
        svc.register_contract(
            {
                "topic": "Plan design recovery read-only probe",
                "rq_ids": ["rq-1"],
                "research_questions": ["Does treatment improve accuracy?"],
                "scope_rq_ids": ["rq-1"],
                "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
            }
        )
        # Ensure legacy policy tables exist for r1_policy_v1-era plan design recovery
        db.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS policy_steps (
                step_id TEXT PRIMARY KEY,
                action_job_id TEXT,
                decision_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS policy_science_mandates (
                mandate_version TEXT PRIMARY KEY,
                parent_version TEXT,
                data_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        mandate_version = "mandate-plan-1"
        proposal_version_id = "prop-v1"
        mandate_body = {
            "target_stage": "experiment_plan",
            "plan_proposal_version_id": proposal_version_id,
        }
        db.execute(
            "INSERT INTO policy_science_mandates VALUES (?,?,?,?)",
            (mandate_version, None, canonical(mandate_body), stamp),
        )

        profile = _profile()
        cfg = {"mode": "fake", "profile": profile.model_dump(mode="json")}
        op_id = "plan-op-" + uuid.uuid4().hex[:8]
        runtime = RuntimeService(db.conn)
        with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config=cfg, budget_microusd=1_000_000) as exc:
            decision = {
                "action": "author_artifact",
                "artifact_kind": "experiment_plan",
                "mandate_version": mandate_version,
                "review_policy_version": PLAN_POLICY,
                "parent_versions": [proposal_version_id],
            }
            step_job_id = start_job(db, kind="policy_step_action", phase="policy", payload={"step": "s1"})
            db.execute(
                "INSERT INTO policy_steps(step_id, action_job_id, decision_json) VALUES (?,?,?)",
                ("step-1", step_job_id, canonical(decision)),
            )
            with job_scope(db, step_job_id):
                author_job_id = start_job(
                    db,
                    kind="policy_author_experiment_plan",
                    phase="policy",
                    payload={"decision": decision},
                )
            packet = {
                "topic": {"scope_rq_ids": ["rq-1"]},
                "upstream": [{"kind": "proposal", "version_id": proposal_version_id}],
                "mandate_version": mandate_version,
                "experimental_materials": {"target_rq_ids": ["rq-1"], "resources": []},
            }
            plan_payload = {
                "proposal_version_id": proposal_version_id,
                "mandate_version": mandate_version,
                "rq_ids": ["rq-1"],
                "purpose": "exploratory",
                "objective": "Measure treatment vs control under a fixed benchmark.",
                "hypothesis": "Treatment changes accuracy under controlled inputs.",
                "alternative_explanations": ["Prompt-length sensitivity rather than treatment mechanism"],
                "conditions": ["control", "treatment"],
                "falsification": "Delta <= 0 refutes hypothesis.",
                "independent_unit": "item",
                "sampling_plan": "Sample 10 items per condition.",
                "sample_size_rationale": "10 items suffice for baseline check.",
                "units": ["u1", "u2"],
                "randomization": "Stratified assignment per unit.",
                "protocol": [
                    {
                        "node_id": "eval",
                        "kind": "model",
                        "purpose": "Evaluate unit",
                        "system": "Evaluate faithfully.",
                        "user": "Score {unit_id} in {condition}.",
                    }
                ],
                "analysis": {
                    "estimand": "Mean accuracy difference",
                    "metrics": ["accuracy"],
                    "independent_unit": "item",
                    "aggregation": "mean",
                    "missing_rule": "error",
                    "uncertainty_method": "bootstrap",
                    "interpretation_rules": ["Support if lower CI > 0."],
                },
                "resource_requirements": {},
                "stop_conditions": ["Budget exhausted"],
                "decision_rules": ["Accept if delta >= 0.05"],
            }
            contract = contract_for_call("policy_author_experiment_plan", canonical(packet)).model_copy(
                update={"version": "structured-output/v1", "correction_policy": None}
            )
            request_base = {
                "system": "Author plan",
                "user": canonical(packet),
                "output_contract": contract.model_dump(mode="json", by_alias=True),
                "output_channel": channel_for(profile),
                "processing_version": WIRE_PROCESSING_VERSION,
            }
            prepared = prepare_call(
                profile,
                wire_messages(request_base),
                [],
                output_limit=4096,
                parameters=wire_parameters(request_base),
            )
            request = {**request_base, "prepared": prepared.model_dump(mode="json")}
            ops = OperationService(db.conn)
            ops.initialize()
            _ensure_legacy_tables(db.conn)
            ops.prepare(
                op_id,
                job_id=author_job_id,
                kind="policy_author_experiment_plan",
                profile=profile,
                prepared=prepared,
                request=request,
            )
            db.conn.commit()
            ops.claim(op_id)
            raw = _raw_http_response(prepared, status_code=200, content_obj=plan_payload)
            ops.capture_raw(op_id, 1, raw)
            ops.process_saved(op_id)
            raw_row = db.fetchone("SELECT raw_id FROM execution_raw_responses WHERE operation_id=?", (op_id,))
            err_payload = {
                "original_error": {
                    "code": "experiment_plan_invalid",
                    "failures": [
                        {
                            "field_path": ["protocol", 0],
                            "message": "Model nodes require an exact profile version and call bound",
                        }
                    ],
                }
            }
            db.execute(
                "INSERT INTO execution_processing VALUES (?,?,?,?,?,NULL,?,?,?)",
                (
                    "proc-sem-" + uuid.uuid4().hex[:8],
                    op_id,
                    raw_row["raw_id"],
                    "output-semantic/v1",
                    "invalid",
                    "experiment_plan_invalid",
                    canonical(err_payload),
                    stamp,
                ),
            )
            db.conn.commit()
            runtime.finish(exc["execution_id"], "failed", error="Execution binding deferred")

        if with_saved_interpretation:
            # Preview first on RW connection (read-only logic) to compute exact expected canonical rows,
            # then seed them as if an old run had already applied plan-design-recovery.
            origin = legacy_ro_adapter._plan_origin(db.conn, op_id)
            preview_done = legacy_ro_adapter._plan_preview(origin, True)
            req_payload = legacy_ro_adapter._plan_request(origin)
            db.execute(
                "INSERT INTO execution_processing VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    origin["proof"]["processing_id"],
                    op_id,
                    origin["proof"]["raw_id"],
                    PLAN_DESIGN_PROCESSOR,
                    "valid",
                    canonical(origin["result"]),
                    "plan_execution_binding_deferred",
                    canonical(origin["result"]["original_errors"]),
                    stamp,
                ),
            )
            db.execute(
                "INSERT INTO execution_commands VALUES (?,?,?,?,?,?)",
                (
                    "plan-design-recovery:" + op_id,
                    digest(req_payload),
                    "plan_design_recovery",
                    exc["execution_id"],
                    canonical(preview_done),
                    stamp,
                ),
            )
            db.conn.commit()

        return {"db_path": db_path, "operation_id": op_id, "job_id": author_job_id}
    finally:
        db.close()


def test_preview_and_verified_plan_design_recovery_readonly(tmp_path: Path):
    ws = tmp_path / "plan_design_ro_ws"
    info = _build_plan_design_recovery_db(ws, with_saved_interpretation=False)
    db_path = info["db_path"]

    assert plan_design_applicable({"request": {"output_contract": {"role": "policy_author_experiment_plan", "version": "structured-output/v1"}}}) is True
    assert plan_design_applicable({"request": {"output_contract": {"role": "policy_author_experiment_plan", "version": "structured-output/v2"}}}) is False
    assert plan_design_applicable(None) is False

    _freeze_dir(ws)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}

        adapter = LegacyReadOnlyAdapter(db_path)
        preview_res = adapter.preview_plan_design_recovery(info["operation_id"])
        assert preview_res["status"] == "ready"
        assert preview_res["recovery_kind"] == "plan_design"
        assert preview_res["existing_processing"] is False
        assert preview_res["consumer_valid"] is True
        assert preview_res["scientific_content_equal"] is True
        assert preview_res["execution_authorized"] is False
        assert preview_res["model_calls_required_for_recovery"] == 0
        assert preview_res["cost_microusd"] == 0
        assert preview_res["allowed_actions"] == ["apply_local_recovery"]

        assert adapter.verified_plan_design_output(info["operation_id"], job_id=info["job_id"]) is None

        with open_readonly_sqlite(db_path) as conn:
            assert preview_plan_design_recovery(conn, info["operation_id"]) == preview_res
            assert verified_plan_design_output(conn, info["operation_id"]) is None
            with pytest.raises(OutputIssue) as issue:
                require_plan_design_interpretation(conn, info["job_id"])
            assert issue.value.diagnostics["classification"] == "consumer_contract"
            assert issue.value.diagnostics["final_reason"] == "apply_original_plan_design_recovery"

        assert ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_dir(ws)

    # Also test a DB with pre-existing plan-design-interpretation/v2 record
    ws_saved = tmp_path / "plan_design_saved_ws"
    saved_info = _build_plan_design_recovery_db(ws_saved, with_saved_interpretation=True)
    _freeze_dir(ws_saved)
    try:
        saved_adapter = LegacyReadOnlyAdapter(saved_info["db_path"])
        saved_preview = saved_adapter.preview_plan_design_recovery(saved_info["operation_id"])
        assert saved_preview["existing_processing"] is True
        assert saved_preview["allowed_actions"] == []

        verified = saved_adapter.verified_plan_design_output(
            saved_info["operation_id"], job_id=saved_info["job_id"]
        )
        assert verified is not None
        assert verified["semantic_validation_required"] is True
        assert verified["result"]["purpose"] == "exploratory"
        with open_readonly_sqlite(saved_info["db_path"]) as conn:
            require_plan_design_interpretation(conn, saved_info["job_id"])
            assert verified_plan_design_output(conn, saved_info["operation_id"])["processing_id"] == verified["processing_id"]
    finally:
        _unfreeze_dir(ws_saved)


# ---------------------------------------------------------------------------
# 6. Source Review Reference Recovery Read-Only Preview & Verification
# ---------------------------------------------------------------------------


def _build_source_review_recovery_db(ws: Path, *, with_saved_interpretation: bool = False) -> dict:
    db_path = _setup_core_v2_db(ws, wal=False)
    db = Database(db_path, initialize=False)
    try:
        stamp = now()
        db.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS policy_research_rounds (
                round_id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS policy_topic_core_records (
                record_id TEXT PRIMARY KEY,
                round_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                packet_json TEXT NOT NULL,
                result_json TEXT NOT NULL
            );
            """
        )

        round_id = "round-src-1"
        raw_bytes = b"%PDF-1.4\narXiv:2401.12345v1 [cs.LG] 1 Jan 2024\nSynthetic paper body."
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        blobs_dir = ws / "blobs"
        blobs_dir.mkdir(parents=True, exist_ok=True)
        raw_rel = "source_paper.pdf"
        (blobs_dir / raw_rel).write_bytes(raw_bytes)

        header_text = "arXiv:2401.12345v1 [cs.LG] 1 Jan 2024"
        full_text = header_text + "\n\nSynthetic paper body."
        parser_ident = {
            "name": "fixture",
            "version": "1.0",
            "config": {},
            "resources_sha256": "0" * 64,
        }
        parsed_doc = {
            "parser": parser_ident,
            "text": full_text,
            "structure": {
                "document": {
                    "texts": [
                        {
                            "label": "page_header",
                            "orig": header_text,
                            "text": header_text,
                            "prov": [{"page_no": 1}],
                        }
                    ]
                }
            },
            "spans": [
                {
                    "key": "s1",
                    "kind": "text",
                    "page": 1,
                    "start": 0,
                    "end": len(full_text),
                    "origin": "fixture",
                }
            ],
        }
        cache_key = hashlib.sha256(raw_bytes + json.dumps(parser_ident, sort_keys=True).encode("utf-8")).hexdigest()
        proc_ws = processing_workspace(ws, round_id)
        cache_dir = proc_ws / "parser-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{cache_key}.json").write_text(json.dumps(parsed_doc), encoding="utf-8")

        round_data = {
            "round_id": round_id,
            "processing_policy": FRESH_PROCESSING,
            "original_inputs": [{"document_sha256": raw_sha}],
            "materials": {"papers": [], "documents": [{"document_sha256": raw_sha}]},
        }

        profile = _profile()
        cfg = {"mode": "fake", "round_id": round_id, "profile": profile.model_dump(mode="json")}
        op_id = "src-op-" + uuid.uuid4().hex[:8]
        runtime = RuntimeService(db.conn)
        with execution_scope(db, kind="source_review_fixture", source="cli", actor="fixture-user", config=cfg, budget_microusd=1_000_000) as exc:
            db.execute(
                "INSERT INTO policy_research_rounds(round_id, data_json) VALUES (?,?)",
                (round_id, canonical(round_data)),
            )
            paper_id = "paper-1"
            db.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (paper_id, "Synthetic Paper", raw_rel, raw_sha, raw_rel, "fake", "parsed", stamp),
            )
            ingest_job_id = start_job(db, kind="p1a_ingest", phase="p1a", payload={"paper_id": paper_id})
            db.execute("UPDATE jobs SET status='done' WHERE job_id=?", (ingest_job_id,))
            db.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES (?,?,?,?,?)",
                (
                    paper_id,
                    "paper_ingested",
                    paper_id,
                    canonical(
                        {
                            "raw_sha256": raw_sha,
                            "processing_scope": round_id,
                            "job_id": ingest_job_id,
                            "execution_id": exc["execution_id"],
                            "parser_workspace": str(proc_ws),
                        }
                    ),
                    stamp,
                ),
            )
            admit_job_id = start_job(
                db,
                kind="policy_admit_evidence",
                phase="policy",
                payload={"decision": {"action": "admit_evidence"}},
            )
            admit_result = {
                "status": "admitted",
                "paper_id": paper_id,
                "source_state": {"paper_id": paper_id, "document_sha256": raw_sha},
            }
            db.execute(
                "UPDATE jobs SET status='done', result=? WHERE job_id=?",
                (canonical(admit_result), admit_job_id),
            )
            db.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES (?,?,?,?,?)",
                (paper_id, "source_action_completed", admit_job_id, canonical({"result": admit_result}), stamp),
            )

            alias_id = f"input-document:{raw_sha}"
            selected_id = "hit-selected-1"
            candidates = [
                {
                    "candidate_id": selected_id,
                    "url": "https://arxiv.org/pdf/2401.12345v1",
                    "external_id": "2401.12345v1",
                },
                {
                    "candidate_id": alias_id,
                    "source": "original_input",
                    "source_identity": raw_sha,
                },
            ]
            draft_body = {
                "items": [
                    {
                        "candidate_id": selected_id,
                        "role": "core",
                        "reason": "Core matched paper",
                        "rq_ids": ["rq-1"],
                        "technical_approach": "Controlled method",
                        "limitations": [],
                    }
                ],
                "coverage_gaps": [],
            }
            draft_packet_body = {
                "protocol": TOPIC_CORE_PROTOCOL,
                "round_id": round_id,
                "core_set_id": "coreset-1",
                "core_set_sha256": "b" * 64,
                "target_sha256": "c" * 64,
                "kind": "core_sources_draft",
                "review_packet": {
                    "allowed_rq_ids": ["rq-1"],
                    "artifact": {
                        "source_selection_policy": {"protocol": SOURCE_POLICY_PROTOCOL, "max_sources": 4},
                        "candidates": candidates,
                    },
                },
            }
            draft_sha = digest(draft_packet_body)
            draft_packet = {**draft_packet_body, "packet_sha256": draft_sha, "packet_id": "topic-core-packet-" + draft_sha[:24]}
            draft_record_id = "rec-draft-1"
            db.execute(
                "INSERT INTO policy_topic_core_records VALUES (?,?,?,?,?)",
                (draft_record_id, round_id, "core_sources_draft", canonical(draft_packet), canonical(draft_body)),
            )

            review_packet_body = {
                "protocol": TOPIC_CORE_PROTOCOL,
                "round_id": round_id,
                "core_set_id": "coreset-1",
                "core_set_sha256": "b" * 64,
                "target_sha256": "c" * 64,
                "kind": "core_sources_review",
                "core_sources_id": draft_record_id,
                "review_packet": {
                    "allowed_rq_ids": ["rq-1"],
                    "artifact": {
                        "source_selection_policy": {"protocol": SOURCE_POLICY_PROTOCOL, "max_sources": 4},
                        "candidates": candidates,
                        "core_sources": {
                            "record_id": draft_record_id,
                            "packet_sha256": draft_sha,
                            **draft_body,
                        },
                    },
                },
            }
            rev_sha = digest(review_packet_body)
            review_packet = {**review_packet_body, "packet_sha256": rev_sha, "packet_id": "topic-core-packet-" + rev_sha[:24]}

            review_body = {
                "verdict": "accepted",
                "findings": [
                    {
                        "criterion": c,
                        "candidate_ids": [alias_id],
                        "verdict": "accepted",
                        "reason": f"Matches {c}",
                    }
                    for c in ("topic_relevance", "technical_coverage", "redundancy", "selection_bound")
                ],
            }

            review_job_id = start_job(db, kind="topic_core_sources_review", phase="topic_core", payload={"packet": review_packet})
            contract = OutputContract(
                role="topic_core_sources_review",
                schema=legacy_ro_adapter._CoreSourcesReview.model_json_schema(),
                semantic_validator="topic_core_sources_review/v1",
                version="structured-output/v1",
            )
            request_base = {
                "system": "Review core sources",
                "user": canonical(review_packet),
                "output_contract": contract.model_dump(mode="json", by_alias=True),
                "output_channel": channel_for(profile),
                "processing_version": WIRE_PROCESSING_VERSION,
            }
            prepared = prepare_call(
                profile,
                wire_messages(request_base),
                [],
                output_limit=4096,
                parameters=wire_parameters(request_base),
            )
            request = {**request_base, "prepared": prepared.model_dump(mode="json")}
            ops = OperationService(db.conn)
            ops.initialize()
            _ensure_legacy_tables(db.conn)
            ops.prepare(
                op_id,
                job_id=review_job_id,
                kind="topic_core_sources_review",
                profile=profile,
                prepared=prepared,
                request=request,
            )
            db.conn.commit()
            ops.claim(op_id)
            raw = _raw_http_response(prepared, status_code=200, content_obj=review_body)
            ops.capture_raw(op_id, 1, raw)
            ops.process_saved(op_id)
            raw_row = db.fetchone("SELECT raw_id FROM execution_raw_responses WHERE operation_id=?", (op_id,))
            db.execute(
                "INSERT INTO execution_processing VALUES (?,?,?,?,?,NULL,?,?,?)",
                (
                    "proc-sem-" + uuid.uuid4().hex[:8],
                    op_id,
                    raw_row["raw_id"],
                    "output-semantic/v1",
                    "invalid",
                    "topic_core_contract_invalid",
                    canonical({"original_error": {"code": "topic_core_contract_invalid", "message": COVERAGE_ERROR}}),
                    stamp,
                ),
            )
            db.conn.commit()
            runtime.finish(exc["execution_id"], "failed", error="Source review reference mismatch")

        if with_saved_interpretation:
            origin = legacy_ro_adapter._source_origin(db.conn, op_id)
            preview_done = legacy_ro_adapter._source_preview(origin, True)
            req_payload = legacy_ro_adapter._source_request(origin)
            db.execute(
                "INSERT INTO execution_processing VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    origin["proof"]["processing_id"],
                    op_id,
                    origin["proof"]["raw_id"],
                    SOURCE_REVIEW_PROCESSOR,
                    "valid",
                    canonical(origin["result"]),
                    "source_review_work_reference_interpreted",
                    canonical(origin["result"]["original_errors"]),
                    stamp,
                ),
            )
            db.execute(
                "INSERT INTO execution_commands VALUES (?,?,?,?,?,?)",
                (
                    "source-review-reference-recovery:" + op_id,
                    digest(req_payload),
                    "source_review_reference_recovery",
                    exc["execution_id"],
                    canonical(preview_done),
                    stamp,
                ),
            )
            db.conn.commit()

        return {
            "db_path": db_path,
            "operation_id": op_id,
            "job_id": review_job_id,
            "selected_id": selected_id,
        }
    finally:
        db.close()


def test_preview_and_verified_source_review_recovery_readonly(tmp_path: Path):
    ws = tmp_path / "source_review_ro_ws"
    info = _build_source_review_recovery_db(ws, with_saved_interpretation=False)
    db_path = info["db_path"]

    assert source_review_applicable({"request": {"output_contract": {"role": "topic_core_sources_review", "version": "structured-output/v1"}}}) is True
    assert source_review_applicable({"request": {"output_contract": {"role": "topic_core_sources_review", "version": "structured-output/v2"}}}) is False
    assert source_review_applicable(None) is False

    _freeze_dir(ws)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}

        adapter = LegacyReadOnlyAdapter(db_path)
        preview_res = adapter.preview_source_review_recovery(info["operation_id"])
        assert preview_res["status"] == "ready"
        assert preview_res["recovery_kind"] == "source_review_reference"
        assert preview_res["existing_processing"] is False
        assert preview_res["consumer_valid"] is True
        assert preview_res["publication_allowed"] is False
        assert preview_res["model_calls_required_for_recovery"] == 0
        assert preview_res["cost_microusd"] == 0
        assert preview_res["source_reference_interpretation"]["version_not_established"] is True
        assert preview_res["allowed_actions"] == ["apply_local_recovery"]

        assert adapter.verified_source_review_output(info["operation_id"], job_id=info["job_id"]) is None

        with open_readonly_sqlite(db_path) as conn:
            assert preview_source_review_recovery(conn, info["operation_id"]) == preview_res
            assert verified_source_review_output(conn, info["operation_id"]) is None

        assert ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_dir(ws)

    # Also test a DB with pre-existing source-review-reference-interpretation/v1 record
    ws_saved = tmp_path / "source_review_saved_ws"
    saved_info = _build_source_review_recovery_db(ws_saved, with_saved_interpretation=True)
    _freeze_dir(ws_saved)
    try:
        saved_adapter = LegacyReadOnlyAdapter(saved_info["db_path"])
        saved_preview = saved_adapter.preview_source_review_recovery(saved_info["operation_id"])
        assert saved_preview["existing_processing"] is True
        assert saved_preview["allowed_actions"] == []

        verified = saved_adapter.verified_source_review_output(
            saved_info["operation_id"], job_id=saved_info["job_id"]
        )
        assert verified is not None
        assert verified["semantic_validation_required"] is True
        assert all(
            f["candidate_ids"] == [saved_info["selected_id"]]
            for f in verified["result"]["findings"]
        )
    finally:
        _unfreeze_dir(ws_saved)


# ---------------------------------------------------------------------------
# 7. Extended Phase 3 Read-Only Matrix & Full HTTP 409 Write-Block Audit
# ---------------------------------------------------------------------------


def _build_synthetic_era_workspace(ws: Path, era_tag: str) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    db_path = ws / "research.db"
    stamp = "2026-01-15T00:00:00Z"

    if era_tag == "v25":
        db_path = _setup_core_v2_db(ws, wal=False)
        db = Database(db_path, initialize=False)
        try:
            svc = ResearchService(db.conn)
            contract = svc.register_contract({
                "topic": f"Era {era_tag} topic",
                "rq_ids": ["rq-1"],
                "research_questions": ["Does intervention improve score?"],
                "scope_rq_ids": ["rq-1"],
                "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
            })
            _ensure_mandate(db.conn, contract["version_id"])
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    ("p1", "Seed Paper", "fixture", "h-p1", "fixture", "fake", "parsed", stamp),
                )
                conn.execute(
                    "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("s1", "p1", 1, "Results", "Effect observed.", "sh1", stamp),
                )
                conn.execute(
                    "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("e1", "p1", "s1", "atom", "Bounded gain observed.", "{}", "Effect observed.", "admitted", "accepted_with_limits", stamp),
                )
                gap_data = {
                    "gap_id": "g1", "motif": "missing_bridge", "claim": "Gap claim.",
                    "evidence_ids": ["e1"], "mechanism_ids": [], "conditions": [],
                    "reason": "Missing contrast.", "rq_ids": ["rq-1"],
                }
                conn.execute(
                    "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                    ("material:gap:g1", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "g1", "data": gap_data}), stamp),
                )
            svc.create_version({
                "artifact_id": "idea-v25",
                "kind": "idea",
                "expected_head": None,
                "topic_contract_version": contract["version_id"],
                "idempotency_key": "idea-v25",
                "reason": "Seed v25 idea",
                "execution_context": {"source": "test", "actor": "tester"},
                "payload": {
                    "title": "Era v25 Idea",
                    "gap_id": "g1",
                    "operator": "measurement",
                    "mechanism": "Measure effect.",
                    "prediction": "Effect holds.",
                    "falsifier": "No effect.",
                    "evidence_ids": ["e1"],
                    "mechanism_ids": [],
                    "rq_ids": ["rq-1"],
                },
            })
        finally:
            db.close()
    else:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript(
                """
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE papers (
                    paper_id TEXT PRIMARY KEY, title TEXT, source_path TEXT,
                    raw_sha256 TEXT, raw_path TEXT, mode TEXT, status TEXT, created_at TEXT
                );
                CREATE TABLE evidence (
                    evidence_id TEXT PRIMARY KEY, paper_id TEXT, section_id TEXT, kind TEXT,
                    claim TEXT, payload TEXT, quote TEXT, status TEXT, review_status TEXT, created_at TEXT
                );
                CREATE TABLE p3_proposals (
                    proposal_id TEXT PRIMARY KEY, title TEXT, status TEXT,
                    content_sha256 TEXT, content_json TEXT, content_md TEXT,
                    created_at TEXT, updated_at TEXT
                );
                CREATE TABLE p3_claims (
                    claim_id TEXT PRIMARY KEY, proposal_id TEXT, section TEXT,
                    text TEXT, evidence_ids TEXT
                );
                CREATE TABLE reviews (
                    review_id TEXT PRIMARY KEY, target_kind TEXT, target_id TEXT,
                    verdict TEXT, findings TEXT, scores TEXT, created_at TEXT
                );
                CREATE TABLE jobs (
                    job_id TEXT PRIMARY KEY, paper_id TEXT, kind TEXT, phase TEXT,
                    status TEXT, payload TEXT, error TEXT, created_at TEXT, finished_at TEXT
                );
                CREATE TABLE calls (
                    call_id TEXT PRIMARY KEY, job_id TEXT, kind TEXT, phase TEXT,
                    model TEXT, attempt INTEGER, cost_microusd INTEGER, held_microusd INTEGER,
                    error TEXT, created_at TEXT
                );
                """
            )
            prop_json = json.dumps({
                "title": f"Legacy Proposal {era_tag}",
                "problem": "Legacy problem",
                "gap": "Legacy gap",
                "idea": "Legacy idea",
                "method": ["Step 1"],
                "validation": ["Check 1"],
                "claims": [{"section": "method", "text": "Legacy claim", "evidence_ids": ["e1"]}],
            })
            conn.execute("INSERT INTO papers VALUES('p1','Legacy Paper','src','sha','src','fake','parsed',?)", (stamp,))
            conn.execute("INSERT INTO evidence VALUES('e1','p1','s1','atom','Legacy evidence','{}','Quote','admitted','accepted',?)", (stamp,))
            conn.execute(
                "INSERT INTO p3_proposals VALUES('prop-legacy','Legacy Proposal','accepted_with_limits',?,?, '# Legacy Proposal', ?, ?)",
                (hashlib.sha256(prop_json.encode()).hexdigest(), prop_json, stamp, stamp),
            )
            conn.execute("INSERT INTO p3_claims VALUES('c1','prop-legacy','method','Legacy claim','[\"e1\"]')")
            conn.execute("INSERT INTO reviews VALUES('rev-1','p3_proposal','prop-legacy','accepted_with_limits','[]','{}',?)", (stamp,))
            conn.execute("INSERT INTO calls VALUES('call-1','job-1','policy_author_proposal','p3','deepseek-chat',1,120,0,NULL,?)", (stamp,))

            if era_tag in {"v22", "v23", "v24", "survey_08_rubric_drift"}:
                conn.executescript(
                    """
                    CREATE TABLE p2_corpus (paper_id TEXT PRIMARY KEY);
                    CREATE TABLE p2_gaps (gap_id TEXT PRIMARY KEY, claim TEXT);
                    CREATE TABLE policy_runs (
                        policy_run_id TEXT PRIMARY KEY, status TEXT, mode TEXT,
                        error TEXT, started_at TEXT, ended_at TEXT
                    );
                    CREATE TABLE policy_steps (
                        step_id TEXT PRIMARY KEY, step INTEGER, action TEXT,
                        role TEXT, status TEXT, error TEXT, created_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO p2_corpus VALUES('p1')")
                conn.execute("INSERT INTO p2_gaps VALUES('g1','Legacy gap')")
                conn.execute("INSERT INTO policy_runs VALUES('pr-1','plan_reviewed','fake',NULL,?,?)", (stamp, stamp))
                conn.execute("INSERT INTO policy_steps VALUES('ps-1',1,'author','author','completed',NULL,?)", (stamp,))

            if era_tag in {"v23", "v24", "survey_08_rubric_drift"}:
                conn.executescript(
                    """
                    CREATE TABLE rubric_versions (version TEXT PRIMARY KEY, rubric_id TEXT, criteria_json TEXT, validation TEXT, supporting_runs TEXT, status TEXT);
                    CREATE TABLE rubric_assignments (scope_key TEXT PRIMARY KEY, version TEXT);
                    CREATE TABLE rubric_evaluations (proposal_id TEXT, rubric_version TEXT, ratings_json TEXT, summary TEXT);
                    CREATE TABLE rubric_proposals (proposal_id TEXT PRIMARY KEY, target_version TEXT, status TEXT);
                    """
                )
                criteria = json.dumps([{"id": "c1", "name": "Clarity"}])
                if era_tag == "survey_08_rubric_drift":
                    # Simulate drifted survey_08 rubric_policy with non-default schema tokens
                    conn.execute(
                        "INSERT INTO rubric_versions VALUES('survey-v8-drift','survey_08_drift', ?, '{\"drift\":true}', '[\"survey_08\"]', 'active')",
                        (criteria,),
                    )
                    conn.execute("INSERT INTO rubric_assignments VALUES('default','survey-v8-drift')")
                    conn.execute("INSERT INTO rubric_evaluations VALUES('prop-legacy','survey-v8-drift','[{\"criterion\":\"c1\",\"score\":4}]','Drifted survey rubric')")
                else:
                    conn.execute("INSERT INTO rubric_versions VALUES('rub-v1','default',?,'null','[]','active')", (criteria,))
                    conn.execute("INSERT INTO rubric_assignments VALUES('default','rub-v1')")
                    conn.execute("INSERT INTO rubric_evaluations VALUES('prop-legacy','rub-v1','[]','Standard')")

            if era_tag == "v24":
                conn.executescript(
                    """
                    CREATE TABLE research_contracts (version_id TEXT PRIMARY KEY, content_hash TEXT, payload_json TEXT, created_at TEXT);
                    CREATE TABLE research_heads (artifact_id TEXT PRIMARY KEY, version_id TEXT);
                    CREATE TABLE research_versions (
                        version_id TEXT PRIMARY KEY, artifact_id TEXT, kind TEXT, revision_number INTEGER,
                        parent_version_id TEXT, lineage_id TEXT, content_hash TEXT, canonicalization_version TEXT,
                        topic_contract_version TEXT, payload_json TEXT, dependencies_json TEXT,
                        evidence_json TEXT, materials_json TEXT, requirements_json TEXT, provenance_json TEXT,
                        job_id TEXT, created_at TEXT
                    );
                    CREATE TABLE research_commands (
                        idempotency_key TEXT PRIMARY KEY, request_hash TEXT, kind TEXT,
                        job_id TEXT, result_json TEXT, created_at TEXT
                    );
                    """
                )
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.commit()
        finally:
            conn.close()
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
    return db_path


@pytest.mark.parametrize(
    "era_tag",
    ["v21", "v22", "v23", "v24", "v25", "survey_08_rubric_drift", "legacy_p3"],
)
def test_extended_ro_matrix_zero_bytes_delta_and_http_surfaces(tmp_path: Path, era_tag: str):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app

    ws = tmp_path / f"era_{era_tag}"
    db_path = _build_synthetic_era_workspace(ws, era_tag)
    db_bytes_before = db_path.read_bytes()

    _freeze_dir(ws)
    try:
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}
        with open_readonly_sqlite(db_path) as conn:
            adapter = LegacyReadOnlyAdapter(conn)
            summary = adapter.summary_projection(run_id=era_tag, label=era_tag, workspace_path=str(ws))
            assert summary["schema_era"]
            detail = adapter.proposal_detail_projection(actions=[])
            assert isinstance(detail, dict)
            ev = adapter.evidence_projection()
            assert "papers" in ev and "evidence" in ev and "claims" in ev
            ledger = adapter.ledger_projection()
            assert "calls" in ledger and "jobs" in ledger
            versions = adapter.versions_projection()
            assert isinstance(versions, dict)
            rubrics = adapter.rubrics_projection()
            assert isinstance(rubrics, dict)
            bundle = adapter.reader_bundle_projection(run_id=era_tag)
            assert bundle["run_id"] == era_tag

        app = create_app([ws], read_only=True)
        with TestClient(app) as client:
            runs = client.get("/api/runs").json()["runs"]
            assert len(runs) == 1
            run_id = runs[0]["run_id"]
            for route in (
                f"/api/runs/{run_id}/reader-bundle",
                f"/api/runs/{run_id}/human-dossier?format=json",
            ):
                resp = client.get(route)
                assert resp.status_code == 200, f"{era_tag} GET {route} failed: {resp.text}"
                assert "no such table" not in resp.text.lower()
            ds_resp = client.get(f"/api/runs/{run_id}/downstream-handoff")
            if era_tag == "v25":
                assert ds_resp.status_code == 200
                assert ds_resp.json()["schema_version"] == "edara.downstream-experiment-handoff/v2"
            else:
                assert ds_resp.status_code in {200, 422}
                assert "no such table" not in ds_resp.text.lower()

        assert db_path.read_bytes() == db_bytes_before
        assert not (ws / "deliveries").exists()
        assert not db_path.with_name(db_path.name + "-wal").exists()
        assert not db_path.with_name(db_path.name + "-shm").exists()
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_dir(ws)


def test_ro_adapter_http_write_routes_return_409_across_ui_surface(tmp_path: Path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app

    ws = tmp_path / "ro_http_surface"
    _build_synthetic_era_workspace(ws, "v25")
    human_ctx = {"source": "human", "actor": "reviewer"}

    _freeze_dir(ws)
    try:
        with TestClient(create_app([ws], read_only=True)) as client:
            run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            write_routes = [
                (f"/api/runs/{run_id}/actions", {"action": "annotate", "actor": "reviewer", "reason": "ro block"}),
                (f"/api/runs/{run_id}/rubric-actions", {"action": "reject_candidate", "version": "v1", "actor": "reviewer", "reason": "ro block"}),
                (f"/api/runs/{run_id}/policy-runs/start", {"mode": "fake", "execute": True, "budget_microusd": 1000, "idempotency_key": "ro-1"}),
                (f"/api/runs/{run_id}/policy-runs/pol-1/budget", {"amount_microusd": 1000, "actor": "user", "reason": "ro block", "idempotency_key": "ro-2"}),
                (f"/api/runs/{run_id}/policy-runs/pol-1/pause", {"action": "pause", "expected_control_revision": 0, "idempotency_key": "ro-3", "actor": "user", "reason": "ro block"}),
                (f"/api/runs/{run_id}/executions", {"kind": "policy", "parameters": {"mode": "fake", "budget_microusd": 1000, "idempotency_key": "ro-4"}}),
                (f"/api/runs/{run_id}/budget/open", {"amount_microusd": 1000, "idempotency_key": "ro-5", "actor": "user", "reason": "ro block"}),
                (f"/api/runs/{run_id}/budget/grants", {"amount_microusd": 1000, "idempotency_key": "ro-6", "actor": "user", "reason": "ro block"}),
                (f"/api/runs/{run_id}/executions/exec-1/controls", {"action": "pause", "expected_control_revision": 0, "idempotency_key": "ro-7", "actor": "user", "reason": "ro block"}),
                (f"/api/runs/{run_id}/artifacts/art-1/versions", {"artifact_id": "art-1", "kind": "idea", "payload": {}, "expected_head": None, "topic_contract_version": "tc", "idempotency_key": "ro-8", "reason": "ro block", "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/promotions", {"candidate_version_id": "v1", "expected_candidate_head": "v1", "expected_topic_contract_version": "tc", "expected_selection_revision": 0, "review_bundle_id": "b1", "binding_fingerprint": "fp", "idempotency_key": "ro-9", "reason": "ro block", "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/reviews", {"version_id": "v1", "expected_head": "v1", "expected_topic_contract_version": "tc", "idempotency_key": "ro-10", "mode": "fake", "budget_microusd": 0, "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/rollbacks", {"preview": {}, "idempotency_key": "ro-11", "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/rounds/start", {"preview": {}, "idempotency_key": "ro-12", "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/topic-contract/versions", {"payload": {"topic": "ro block", "questions": [{"rq_id": "rq1", "question": "?"}], "scope_rq_ids": ["rq1"], "required_rq_ids_by_stage": {"idea": ["rq1"], "method": ["rq1"], "proposal": ["rq1"]}}, "expected_version": None, "idempotency_key": "ro-13", "reason": "ro block", "execution_context": human_ctx}),
                (f"/api/runs/{run_id}/downstream-feedback", {"feedback": {"target_version_id": "v1"}, "idempotency_key": "ro-14", "actor": "downstream-experiment"}),
                (f"/api/runs/{run_id}/research-requests/req-1/responses", {"idempotency_key": "ro-15", "expected_mandate_version": "mv-1", "answer": "ro block", "actor": "user"}),
                (f"/api/runs/{run_id}/research-requests/req-1/resources", {"execution_id": "exec-1", "execution_profile_version": "ep-1", "expected_revision": 0, "expected_control_revision": 0, "idempotency_key": "ro-17", "reason": "ro block"}),
                (f"/api/runs/{run_id}/resource-inventory/import-model", {"execution_id": "exec-1", "role": "policy_model_config", "idempotency_key": "ro-18"}),
                (f"/api/runs/{run_id}/experiments", {"plan_version_id": "pv1", "mode": "fake", "idempotency_key": "ro-16", "reason": "ro block"}),
            ]
            for url, payload in write_routes:
                resp = client.post(url, json=payload)
                assert resp.status_code == 409, f"Expected 409 for {url}, got {resp.status_code}: {resp.text}"

        # Verify import-model & supply_resources also return 409 when data_root IS configured and write 0 files to data_root/.workbench
        ro_data_root = tmp_path / "ro_data_root"
        ro_data_root.mkdir()
        with TestClient(create_app([ws], data_root=ro_data_root, read_only=True)) as client_with_root:
            run_id = client_with_root.get("/api/runs").json()["runs"][0]["run_id"]
            resp_imp = client_with_root.post(
                f"/api/runs/{run_id}/resource-inventory/import-model",
                json={"execution_id": "exec-1", "role": "policy_model_config", "idempotency_key": "ro-imp-root"},
            )
            assert resp_imp.status_code == 409, resp_imp.text
            resp_sup = client_with_root.post(
                f"/api/runs/{run_id}/research-requests/req-1/resources",
                json={"execution_id": "exec-1", "execution_profile_version": "ep-1", "expected_revision": 0, "expected_control_revision": 0, "idempotency_key": "ro-sup-root", "reason": "ro block"},
            )
            assert resp_sup.status_code == 409, resp_sup.text
        assert not (ro_data_root / ".workbench").exists()
    finally:
        _unfreeze_dir(ws)

    # Even with a real execution carrying a frozen policy_model_config, read_only=True must return 409 and write 0 files
    ws_core = tmp_path / "ro_import_model_core"
    db_core_path = _setup_core_v2_db(ws_core, wal=False)
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.db import Database as _Database

    db = _Database(db_core_path)
    try:
        with execution_scope(
            db,
            kind="policy",
            config={
                "mode": "fake",
                "policy_model_config": {"profile_id": "ro-frozen-model", "provider": "fake", "model": "fake-model"},
            },
            budget_microusd=1000,
        ) as exc_rec:
            exec_id = exc_rec["execution_id"]
    finally:
        db.close()

    ro_data_root_2 = tmp_path / "ro_data_root_2"
    ro_data_root_2.mkdir()
    _freeze_dir(ws_core)
    try:
        with TestClient(create_app([ws_core], data_root=ro_data_root_2, read_only=True)) as client_core:
            rid = client_core.get("/api/runs").json()["runs"][0]["run_id"]
            resp_imp_real = client_core.post(
                f"/api/runs/{rid}/resource-inventory/import-model",
                json={"execution_id": exec_id, "role": "policy_model_config", "idempotency_key": "ro-imp-real"},
            )
            assert resp_imp_real.status_code == 409, resp_imp_real.text
        assert not (ro_data_root_2 / ".workbench").exists()
    finally:
        _unfreeze_dir(ws_core)


def test_science_observation_projection_marks_answered_vs_unanswered_requests(tmp_path: Path):
    from edara.framework.experiments.responsibility import (
        read_mandate,
        write_research_request,
        write_research_response,
    )
    from edara.framework.ui.current import snapshot as current_snapshot

    # 1. core_v2 32-table DB: answered request in execution_commands/research_commands
    ws_v2 = tmp_path / "ro_science_requests_v2"
    db_v2_path = _setup_core_v2_db(ws_v2, wal=False)
    db = Database(db_v2_path, initialize=False)
    try:
        svc = ResearchService(db.conn)
        contract = svc.register_contract(
            {
                "topic": "Science observation answered flag probe",
                "rq_ids": ["rq-1"],
                "research_questions": ["Does the mechanism hold?"],
                "scope_rq_ids": ["rq-1"],
                "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
            }
        )
        _ensure_mandate(db.conn, contract["version_id"])
        mandate_version = read_mandate(db.conn)["mandate_version"]
        with db.transaction() as conn:
            req_answered = write_research_request(
                conn,
                {
                    "status": "needs_user_decision",
                    "question": "Which baseline should be retained?",
                    "reason": "Answered decision probe",
                    "expected_mandate_version": mandate_version,
                    "idempotency_key": "ro-sci-req-answered",
                    "options": ["Baseline A"],
                },
            )
            req_pending = write_research_request(
                conn,
                {
                    "status": "needs_user_decision",
                    "question": "Which follow-up ablation should run?",
                    "reason": "Pending decision probe",
                    "expected_mandate_version": mandate_version,
                    "idempotency_key": "ro-sci-req-pending",
                    "options": ["Ablation B"],
                },
            )
        write_research_response(
            db.conn,
            req_answered["request_id"],
            expected_mandate_version=mandate_version,
            idempotency_key="ro-sci-resp-answered",
            answer="Keep Baseline A.",
            actor="fixture",
        )
    finally:
        db.close()

    _freeze_dir(ws_v2)
    try:
        with open_readonly_sqlite(db_v2_path) as ro_conn:
            proj = LegacyReadOnlyAdapter(ro_conn).science_observation_projection(include_history=False)
            by_id = {r["request_id"]: r for r in proj["requests"]}
            assert by_id[req_answered["request_id"]]["answered"] is True
            assert by_id[req_pending["request_id"]]["answered"] is False
            snap = current_snapshot(ro_conn)
            pending_ids = [r["request_id"] for r in snap["policy"]["requests"]]
            assert req_answered["request_id"] not in pending_ids
            assert pending_ids == [req_pending["request_id"]]
    finally:
        _unfreeze_dir(ws_v2)

    # 2. Legacy policy_science_requests / policy_science_responses tables
    ws_leg = tmp_path / "ro_science_requests_legacy"
    ws_leg.mkdir(parents=True, exist_ok=True)
    db_leg_path = _make_sqlite_with_ddl(
        ws_leg / "research.db",
        (
            "CREATE TABLE policy_science_requests (request_id TEXT PRIMARY KEY, data_json TEXT NOT NULL, created_at TEXT NOT NULL)",
            "CREATE TABLE policy_science_responses (response_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL)",
        ),
    )
    conn = sqlite3.connect(str(db_leg_path))
    try:
        conn.execute(
            "INSERT INTO policy_science_requests VALUES (?,?,?)",
            ("leg-req-1", json.dumps({"status": "needs_user_decision", "question": "Answered legacy?"}), "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO policy_science_requests VALUES (?,?,?)",
            ("leg-req-2", json.dumps({"status": "needs_user_decision", "question": "Pending legacy?"}), "2026-01-01T00:00:01Z"),
        )
        conn.execute(
            "INSERT INTO policy_science_responses VALUES (?,?,?,?)",
            ("leg-resp-1", "leg-req-1", json.dumps({"answer": "Yes"}), "2026-01-01T00:00:02Z"),
        )
        conn.commit()
    finally:
        conn.close()

    _freeze_dir(ws_leg)
    try:
        proj_leg = LegacyReadOnlyAdapter(db_leg_path).science_observation_projection(include_history=False)
        leg_by_id = {r["request_id"]: r for r in proj_leg["requests"]}
        assert leg_by_id["leg-req-1"]["answered"] is True
        assert leg_by_id["leg-req-2"]["answered"] is False
    finally:
        _unfreeze_dir(ws_leg)
