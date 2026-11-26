"""Offline deterministic tests for M2.2 tree_store & RuntimeService long-horizon stability."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.batch import _LocalTreeWorkerManager
from edara.framework.execution.context import execution_scope, inherited_execution_context, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.execution.store import EXECUTION_STATE_MIGRATIONS, canonical, digest, transaction
from edara.framework.experiments import responsibility, store as exp_store, tasks as exp_tasks
from edara.framework.p1a.db import Database, now
from edara.framework.p2.db import ensure_schema as ensure_p2_schema
from edara.framework.policy import runtime as policy_runtime, tree_store, verify_ledger
from edara.framework.policy.tree_engine import (
    TreePipelineEngine,
    build_world_state_summary,
    compute_stage_dependency_digest,
)
from edara.framework.research.models import ExecutionContext
from edara.framework.research.policy import LIGHT_POLICY
from edara.framework.research.service import ResearchService
from tests.framework.test_execution_operations import _prepare, _raw


def _init_db(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db = Database(ws / "research.db")
    rt = RuntimeService(db.conn)
    rt.initialize()
    svc = ResearchService(db.conn)
    svc.initialize()
    exp_store.initialize(db.conn)
    ensure_p2_schema(db)
    tree_store.ensure_tree_schema(db.conn)
    preview = svc.review_policy_preview(LIGHT_POLICY)
    svc.apply_review_policy(
        preview,
        idempotency_key="init-light",
        execution_context={"source": "test", "actor": "setup"},
    )
    stamp = now()
    with transaction(db.conn):
        db.conn.execute(
            "INSERT OR IGNORE INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("p-1", "Paper 1", "fixture", "raw-p1", "raw/p1", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s-1", "p-1", 1, "Results", "Adaptive routing beats uniform allocation.", "sec-p1", stamp),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                "e-1",
                "p-1",
                "s-1",
                "atom",
                "Evidence e-1 supports calibrated gain.",
                "{}",
                "Adaptive routing beats uniform allocation.",
                "admitted",
                "accepted",
                stamp,
            ),
        )
    return ws, db, rt, svc


def _seed_contract(svc: ResearchService) -> dict:
    return svc.register_contract(
        {
            "topic": "Long-horizon runtime verification",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does the mechanism hold?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        }
    )


# ---------------------------------------------------------------------------
# 1. tree_store Immutability Triggers, Unique Trigger Index, & Migrations
# ---------------------------------------------------------------------------


def test_tree_store_immutability_triggers_unique_trigger_index_and_alter_migration(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        contract = _seed_contract(svc)
        ex = rt.submit(
            {"kind": "policy"},
            idempotency_key="store-1",
            budget_microusd=10_000,
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        eid = ex["execution_id"]

        # Verify all 10 execution_state cursor columns exist on fresh schema.
        cols = {c[1] for c in db.conn.execute("PRAGMA table_info(execution_state)")}
        expected_cols = {name for name, _ in EXECUTION_STATE_MIGRATIONS}
        assert expected_cols <= cols

        br = tree_store.insert_branch(
            db.conn,
            branch_id="br-imm-1",
            execution_id=eid,
            artifact_id="art-imm-1",
            kind="idea",
            fork_reason="initial",
        )
        trg = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=eid,
            source_version_id="v-src",
            target_version_id="v-tgt",
            target_kind="idea",
            trigger_kind="experiment_feedback",
            trigger_ref="manifest-imm-1",
            source_sha256="sha-imm",
            affected_fields=["mechanism"],
            failure_attribution="core_hypothesis",
            empirically_validated=True,
            actor="downstream-host",
        )
        ckpt = tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-imm-1",
            execution_id=eid,
            branch_id=br["branch_id"],
            stage="stage_3",
            stage_status="active",
            evidence_bundle_sha256="sha-b",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-b"),
            reopen_trigger_id=trg["trigger_id"],
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
        )

        # BEFORE UPDATE & BEFORE DELETE immutability triggers on all 3 tables.
        for sql in (
            f"UPDATE research_tree_branches SET kind='method' WHERE branch_id='{br['branch_id']}'",
            f"DELETE FROM research_tree_branches WHERE branch_id='{br['branch_id']}'",
            f"UPDATE research_tree_checkpoints SET stage_status='completed' WHERE checkpoint_id='{ckpt['checkpoint_id']}'",
            f"DELETE FROM research_tree_checkpoints WHERE checkpoint_id='{ckpt['checkpoint_id']}'",
            f"UPDATE reopen_triggers SET empirically_validated=0 WHERE trigger_id='{trg['trigger_id']}'",
            f"DELETE FROM reopen_triggers WHERE trigger_id='{trg['trigger_id']}'",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.conn.execute(sql)
            db.conn.rollback()

        # idx_ckpt_unique_trigger enforces global 1-trigger-1-consumption.
        br2 = tree_store.insert_branch(
            db.conn,
            branch_id="br-imm-2",
            execution_id=eid,
            parent_branch_id=br["branch_id"],
            artifact_id="art-imm-2",
            kind="idea",
            fork_reason="divergent_candidate",
        )
        with pytest.raises(sqlite3.IntegrityError):
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-imm-dup-trg",
                execution_id=eid,
                branch_id=br2["branch_id"],
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-b",
                stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-b"),
                reopen_trigger_id=trg["trigger_id"],
                world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
            )
    finally:
        db.close()

    # Legacy ALTER TABLE migration from an older DB without the 10 execution_state cursor columns.
    legacy_db = Database(tmp_path / "legacy" / "research.db")
    try:
        (tmp_path / "legacy").mkdir(parents=True, exist_ok=True)
        legacy_db.conn.executescript(
            """
            CREATE TABLE execution_state (
                execution_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                actor TEXT NOT NULL,
                config_json TEXT NOT NULL,
                config_sha256 TEXT NOT NULL,
                desired_control TEXT NOT NULL DEFAULT 'run',
                control_revision INTEGER NOT NULL DEFAULT 0,
                acknowledged_revision INTEGER NOT NULL DEFAULT 0,
                owner_epoch INTEGER,
                error TEXT,
                created_at TEXT NOT NULL
            );
            INSERT INTO execution_state(execution_id, source, actor, config_json, config_sha256, created_at)
            VALUES ('exec-old-1', 'cli', 'user', '{}', 'sha-old', '2026-01-01T00:00:00Z');
            """
        )
        RuntimeService(legacy_db.conn).initialize()
        migrated_cols = {c[1] for c in legacy_db.conn.execute("PRAGMA table_info(execution_state)")}
        assert {name for name, _ in EXECUTION_STATE_MIGRATIONS} <= migrated_cols
        old_row = dict(
            legacy_db.fetchone("SELECT * FROM execution_state WHERE execution_id='exec-old-1'")
        )
        assert old_row["execution_profile"] == "linear_fast"
        assert old_row["authorization_scope"] == "full_research"
        assert old_row["tree_status"] == "active"
        assert old_row["state_seq"] == 0
    finally:
        legacy_db.close()


# ---------------------------------------------------------------------------
# 2. Async Heartbeat Loop & runtime_lease_lost Clean Abort
# ---------------------------------------------------------------------------


def test_async_heartbeat_loop_and_runtime_lease_lost_clean_abort(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        contract = _seed_contract(svc)
        stages_entered: list[str] = []
        hb_timestamps: list[float] = []

        async def stage_0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            stages_entered.append("stage_0")
            # Let _heartbeat_loop fire at least twice cleanly.
            owner_before = db.fetchone("SELECT heartbeat_at FROM execution_owner WHERE singleton=1")["heartbeat_at"]
            hb_timestamps.append(owner_before)
            await asyncio.sleep(0.08)
            owner_after = db.fetchone("SELECT heartbeat_at FROM execution_owner WHERE singleton=1")["heartbeat_at"]
            hb_timestamps.append(owner_after)
            return {"contract": contract, "llm_calls": 1}

        async def stage_1_2(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            stages_entered.append("stage_1_2")
            return {
                "evidence_bundle_sha256": digest(["hb"]),
                "admitted_evidence_ids": [],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def stage_3(eng: TreePipelineEngine, ctx: dict):
            stages_entered.append("stage_3")
            # Expire the active lease and steal ownership on a separate SQLite handle to simulate lease loss!
            intruder = Database(ws / "research.db")
            try:
                intruder.conn.execute("UPDATE execution_owner SET expires_at=0 WHERE singleton=1")
                intruder.conn.commit()
                RuntimeService(intruder.conn).claim_owner("intruder-worker", ttl_seconds=120)
            finally:
                intruder.close()
            # Wait briefly so _heartbeat_loop detects runtime_lease_lost.
            await asyncio.sleep(0.08)
            with transaction(eng.conn):
                eng.conn.execute(
                    "INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("g-hb", "missing_bridge", "Claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', now()),
                )
            v = eng._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": "Idea HB",
                    "gap_id": "g-hb",
                    "mechanism": "Mechanism HB",
                    "prediction": "Prediction HB",
                    "falsifier": "Falsifier HB",
                    "evidence_ids": [],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="hb test",
            )
            return {"version": v, "llm_calls": 1}

        async def stage_4(eng: TreePipelineEngine, _ctx: dict):
            stages_entered.append("stage_4")
            pytest.fail("stage_4 must never dispatch after runtime_lease_lost")

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "full_research",
                "heartbeat_interval_seconds": 0.02,
            },
            stage_adapters={
                "stage_0": stage_0,
                "stage_1_2": stage_1_2,
                "stage_3": stage_3,
                "stage_4": stage_4,
            },
        )
        res = eng.run(idempotency_key="hb-lease-lost")
        assert hb_timestamps[1] > hb_timestamps[0]
        assert res["status"] == "runtime_lease_lost"
        assert "stage_4" not in stages_entered
        assert stages_entered == ["stage_0", "stage_1_2", "stage_3"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. draining_backtrack Protocol (0 Cancellations, 0 outcome_unknown)
# ---------------------------------------------------------------------------


def test_draining_backtrack_waits_for_inflight_gather_without_cancel_or_jobs_draining(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        contract = _seed_contract(svc)
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        ex = eng._ensure_execution(idempotency_key="drain-exec")
        eid = ex["execution_id"]
        owner = rt.claim_owner("drain-owner", ttl_seconds=120)
        eng._owner_token = owner
        rt.start(eid, owner)
        try:
            br = tree_store.insert_branch(
                db.conn,
                branch_id="br-drain-1",
                execution_id=eid,
                artifact_id="art-drain-1",
                kind="idea",
                fork_reason="initial",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-drain-1",
                execution_id=eid,
                branch_id=br["branch_id"],
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-d",
                stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-d"),
                world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
            )
            # Create a real in-flight dispatching attempt.
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                op_svc, prepared = _prepare(db, "op-inflight-1", "job-inflight-1")
                op_svc.claim("op-inflight-1")

            # begin_branch_drain sets tree_status='draining_backtrack', NEVER jobs.status='draining'.
            draining_state = rt.begin_branch_drain(eid)
            assert draining_state["tree_status"] == "draining_backtrack"
            assert draining_state["status"] == "running"
            assert draining_state["state_seq"] > ex["state_seq"]

            # assert_dispatch blocks new dispatches while draining_backtrack.
            with pytest.raises(RuntimeControlError) as exc_disp:
                rt.assert_dispatch(eid, owner, draining_state["control_revision"])
            assert exc_disp.value.code == "runtime_branch_draining"

            # finish_branch_drain fails while inflight > 0.
            with pytest.raises(RuntimeControlError) as exc_nq:
                rt.finish_branch_drain(eid, branch_id=br["branch_id"], checkpoint_id="ckpt-drain-1")
            assert exc_nq.value.code == "runtime_not_quiescent"

            # Simulate asyncio.gather in-flight tasks settling receipts without task.cancel().
            receipt_recorded = []

            async def _drain_scenario():
                async def inflight_worker():
                    await asyncio.sleep(0.03)
                    raw_resp = _raw(prepared, content='{"answer":"settled-ok"}')
                    op_svc.capture_raw("op-inflight-1", 1, raw_resp)
                    receipt_recorded.append("settled")

                task = asyncio.create_task(inflight_worker())
                eng._inflight_tasks.add(task)
                await eng._drain_inflight_tasks()
                assert not task.cancelled()

            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": draining_state["control_revision"],
                }
            ):
                asyncio.run(_drain_scenario())
            assert receipt_recorded == ["settled"]
            assert rt.inflight(eid) == 0
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE transport_status='outcome_unknown'")["n"] == 0

            finished = rt.finish_branch_drain(
                eid, branch_id=br["branch_id"], checkpoint_id="ckpt-drain-1", tree_status="active"
            )
            assert finished["tree_status"] == "active"
            # New dispatch succeeds again once drain finishes.
            rt.assert_dispatch(eid, owner, finished["control_revision"])
        finally:
            if eng._owner_token is not None:
                rt.release(eng._owner_token)
                eng._owner_token = None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. waiting_design / waiting_downstream Lease Release & Wakeup Reconcile
# ---------------------------------------------------------------------------


def test_waiting_design_and_waiting_downstream_release_lease_and_wakeup_safely(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        contract = _seed_contract(svc)
        # Part A: waiting_design under tree_research + research_preparation
        wait_once = True

        async def s0(eng, _ctx):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng, _c, _ctx):
            return {"evidence_bundle_sha256": "sha-w", "admitted_evidence_ids": ["e-1"], "contradictions": [], "llm_calls": 2}

        async def s3(eng, ctx):
            with transaction(eng.conn):
                eng.conn.execute(
                    "INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("g-wait", "missing_bridge", "Claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', now()),
                )
            v = eng._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=ctx["contract"]["version_id"],
                dependencies=(),
                payload={
                    "title": "Waiting Design Idea",
                    "gap_id": "g-wait",
                    "mechanism": "Calibrated routing",
                    "prediction": "Higher accuracy over baseline",
                    "falsifier": "Refuted if delta <= 0",
                    "evidence_ids": ["e-1"],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="waiting design stage 3",
            )
            rev = eng._review_version(v, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": v, "review": rev, "llm_calls": 9}

        async def s5b(eng, ctx):
            nonlocal wait_once
            res = await eng._default_stage_5b(eng, ctx)
            if wait_once:
                wait_once = False
                return {**res, "waiting_design": True}
            return res

        from edara.framework.research.fake import fake_reviewers
        from tests.framework.test_tree_pipeline_engine import CountingAuthorClient, _cross_family_reviewers

        eng_design = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_preparation",
                "research_tree": {
                    "protocol": "tree-pipeline/v2",
                    "execution_profile": "tree_research",
                    "completion_target": "preparation_ready",
                },
            },
            author_client=CountingAuthorClient(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_0": s0, "stage_1_2": s12, "stage_3": s3, "stage_5b": s5b},
        )
        res_wait = eng_design.run(idempotency_key="wait-design-1")
        assert res_wait["status"] == "waiting_design"
        # Lease was released and assert_quiescent passes.
        assert rt.assert_quiescent()["executions"] is not None
        ex_wait = rt.get_execution(eng_design.execution_id)
        assert ex_wait["status"] == "waiting"
        assert ex_wait["tree_status"] == "waiting_design"
        assert ex_wait["worker"]["lease_valid"] is False
        assert ex_wait["worker"]["lease_expires_at"] is None
        ckpt_wait = tree_store.get_checkpoint(db.conn, res_wait["checkpoint_id"])
        assert ckpt_wait["stage_status"] == "waiting_design"

        # Wakeup execution via RuntimeService.wakeup_execution -> claim_owner -> reconcile -> start.
        woken = rt.wakeup_execution(eng_design.execution_id, owner_id="woken-worker")
        assert woken["status"] == "running"
        assert woken["tree_status"] == "active"
        rt.release(woken["owner_token"])

        res_done = eng_design.resume(eng_design.execution_id)
        assert res_done["status"] == "preparation_ready"

        # Part B: waiting_downstream under rsi_closed_loop + full_research
        ws2, db2, rt2, svc2 = _init_db(tmp_path / "ds")
        try:
            contract2 = _seed_contract(svc2)
            from edara.framework.policy.science import EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, PolicyScienceService
            from edara.framework.policy.science_models import MandatePolicy
            ps2 = PolicyScienceService(db2.conn)
            ps2.initialize()
            m2 = ps2.ensure_mandate(contract2["version_id"])
            pol2 = MandatePolicy.model_validate({k: m2[k] for k in MandatePolicy.model_fields if k in m2}).model_dump(mode="json")
            pol2.update(
                active=True,
                authorization_scope="full_research",
                target_stage="writing_ready",
                allowed_actions=list(dict.fromkeys([*m2["allowed_actions"], *EXPERIMENT_ACTIONS])),
                allowed_artifact_kinds=list(dict.fromkeys([*m2["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
            )
            with transaction(db2.conn):
                ps2._save_mandate({**pol2, "topic_contract_version": contract2["version_id"]}, m2["mandate_version"])
            ds_waited = False

            async def s0_b(eng, _ctx):
                return {"contract": contract2, "llm_calls": 1}

            async def s6_b(eng, ctx):
                nonlocal ds_waited
                if not ds_waited:
                    ds_waited = True
                    return {"waiting_downstream": True}
                return {"outcome_disposition": "positive"}

            eng_ds = TreePipelineEngine(
                ws2,
                db=db2,
                mode="fake",
                config={
                    "execution_profile": "rsi_closed_loop",
                    "authorization_scope": "full_research",
                },
                author_client=CountingAuthorClient(),
                reviewers=_cross_family_reviewers(db2, []),
                stage_adapters={"stage_0": s0_b, "stage_1_2": s12, "stage_3": s3, "stage_6": s6_b},
            )
            res_ds_wait = eng_ds.run(idempotency_key="wait-ds-1")
            assert res_ds_wait["status"] == "waiting_downstream"
            rt2.assert_quiescent()
            ex_ds = rt2.get_execution(eng_ds.execution_id)
            assert ex_ds["tree_status"] == "waiting_downstream"
            assert ex_ds["worker"]["lease_valid"] is False
            assert ex_ds["worker"]["lease_expires_at"] is None

            res_ds_done = eng_ds.resume(eng_ds.execution_id)
            assert res_ds_done["status"] == "completed"
        finally:
            db2.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. Crash Recovery Mid-asyncio.gather & Branch-Scoped outcome_unknown Isolation
# ---------------------------------------------------------------------------


def test_crash_recovery_reconciles_dispatching_to_outcome_unknown_without_resend(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        with execution_scope(db, kind="policy", budget_microusd=50_000) as ex:
            eid = ex["execution_id"]
            op_svc, prepared = _prepare(db, "op-crash-1", "job-crash-1")
            op_svc.claim("op-crash-1")
            held_quote = op_svc.get("op-crash-1")["attempts"][0]["held_microusd"]
            assert held_quote > 0
            # Simulate process crash while attempt is in 'dispatching' (owner lease expired).
            with transaction(db.conn):
                db.conn.execute("UPDATE execution_owner SET expires_at=0 WHERE singleton=1")

        # Fresh owner claims and runs reconcile(execution_id).
        new_owner = rt.claim_owner("recovery-worker", ttl_seconds=120)
        try:
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": new_owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                reconciled = rt.reconcile(eid)
            att = db.fetchone("SELECT * FROM execution_attempts WHERE operation_id='op-crash-1'")
            assert att["transport_status"] == "outcome_unknown"
            assert att["held_microusd"] == held_quote
            assert att["number"] == 1
            # 0 resends: still only 1 attempt row and budget retains unknown hold.
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE operation_id='op-crash-1'")["n"] == 1
            assert reconciled["budget"]["unknown_hold_microusd"] == held_quote
            # Re-running reconcile is idempotent (0 ledger mutation).
            before_dump = list(db.conn.iterdump())
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": new_owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                rt.reconcile(eid)
            assert list(db.conn.iterdump()) == before_dump
        finally:
            rt.release(new_owner)
    finally:
        db.close()


def test_branch_scoped_outcome_unknown_isolates_branch_a_while_sibling_branch_b_completes(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        from edara.framework.research.policy_transition import ROUTING
        from edara.framework.research.policy import PLAN_POLICY

        contract = _seed_contract(svc)
        svc.apply_review_policy(
            svc.review_policy_preview(PLAN_POLICY, author_review_routing=ROUTING),
            idempotency_key="iso-plan-policy",
            execution_context={"source": "test", "actor": "setup"},
        )
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
        )
        ex = eng._ensure_execution(idempotency_key="iso-exec")
        eid = ex["execution_id"]
        owner = rt.claim_owner("iso-owner", ttl_seconds=120)
        rt.start(eid, owner)
        try:
            br_a = tree_store.insert_branch(
                db.conn, branch_id="br-iso-a", execution_id=eid, artifact_id="art-iso-a", kind="idea", fork_reason="initial"
            )
            br_b = tree_store.insert_branch(
                db.conn,
                branch_id="br-iso-b",
                execution_id=eid,
                artifact_id="art-iso-b",
                kind="idea",
                fork_reason="divergent_candidate",
            )
            summary = build_world_state_summary(topic_contract_version=contract["version_id"])
            dep = compute_stage_dependency_digest(contract["version_id"], "sha-iso")
            ckpt_a = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-iso-a",
                execution_id=eid,
                branch_id=br_a["branch_id"],
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-iso",
                stage_dependency_digest=dep,
                world_state_summary=summary,
                score_metrics={"base_score": 0.9},
            )
            ckpt_b = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-iso-b",
                execution_id=eid,
                branch_id=br_b["branch_id"],
                stage="stage_3",
                stage_status="active",
                evidence_bundle_sha256="sha-iso",
                stage_dependency_digest=dep,
                world_state_summary=summary,
                score_metrics={"base_score": 0.8},
            )
            rt.update_tree_cursor(eid, active_branch_id=br_a["branch_id"], active_checkpoint_id=ckpt_a["checkpoint_id"])

            # Bind job-a to br-iso-a (via payload branch_id) and job-b to br-iso-b.
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-iso-a", "research", "author", "p2", "running", canonical({"branch_id": "br-iso-a"}), now()),
                )
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("job-iso-b", "research", "author", "p2", "running", canonical({"branch_id": "br-iso-b"}), now()),
                )
            rt.bind_job("job-iso-a", eid, parent_job_id=eid)
            rt.bind_job("job-iso-b", eid, parent_job_id=eid)

            # Record outcome_unknown on job-iso-a.
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                from tests.framework.test_execution_operations import _prepared

                profile, prepared = _prepared("branch-a")
                op_svc = OperationService(db.conn)
                op_svc.initialize()
                op_svc.prepare(
                    "op-iso-a",
                    job_id="job-iso-a",
                    kind="fixture",
                    profile=profile,
                    prepared=prepared,
                    request={"system": "system", "user": "branch-a", "prepared": prepared.model_dump(mode="json")},
                )
                op_svc.claim("op-iso-a")
                op_svc.record_failure("op-iso-a", 1, FrameworkError("outcome_unknown", "Timed out mid-stream"))

                # Verify RuntimeService isolates ONLY br-iso-a.
                state = rt.get_execution(eid)
                assert state["blocked_branch_ids"] == ["br-iso-a"]
                assert "br-iso-a" in state["branch_outcome_unknown"]
                assert any(r["code"] == "outcome_unknown" and r.get("branch_id") == "br-iso-a" for r in state["blocking_reasons"])

                with pytest.raises(RuntimeControlError) as exc_a:
                    rt.check_job_dependencies("job-iso-a")
                assert exc_a.value.code == "outcome_unknown"
                # Parallel sibling job-iso-b is NOT blocked!
                rt.check_job_dependencies("job-iso-b")

                # forward_candidates() skips br-iso-a and selects br-iso-b.
                fwd = eng.forward_candidates(execution_id=eid)
                assert [c["branch_id"] for c in fwd] == ["br-iso-b"]
        finally:
            rt.release(owner)

        # Now resume TreePipelineEngine on this execution and verify it switches to br-iso-b and completes!
        from tests.framework.test_tree_pipeline_engine import CountingAuthorClient, _cross_family_reviewers

        async def _s3_iso(eng_obj, ctx):
            with transaction(eng_obj.conn):
                eng_obj.conn.execute(
                    "INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("g-iso-b", "missing_bridge", "Claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', now()),
                )
            v = eng_obj._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=ctx["contract"]["version_id"],
                dependencies=(),
                payload={
                    "title": "Sibling B Idea",
                    "gap_id": "g-iso-b",
                    "mechanism": "Orthogonal sibling B mechanism",
                    "prediction": "Higher accuracy on branch B",
                    "falsifier": "Refuted if delta <= 0",
                    "evidence_ids": ["e-1"],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="sibling B stage 3",
            )
            rev = eng_obj._review_version(v, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": v, "review": rev, "llm_calls": 9}

        eng_resume = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            execution_id=eid,
            author_client=CountingAuthorClient(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_3": _s3_iso},
        )
        res = eng_resume.resume(eid)
        assert res["status"] == "plan_reviewed"
        assert res["branch_id"] == "br-iso-b"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. superseded_by_upstream Deadlock Cure
# ---------------------------------------------------------------------------


def test_superseded_by_upstream_resolves_needs_design_deadlock_cleanly(tmp_path):
    ws, db, rt, svc = _init_db(tmp_path)
    try:
        contract = _seed_contract(svc)
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_preparation",
                "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "preparation_ready"},
            },
        )
        ex = eng._ensure_execution(idempotency_key="sup-exec")
        eid = ex["execution_id"]
        owner = rt.claim_owner("sup-owner", ttl_seconds=120)
        eng._owner_token = owner
        rt.start(eid, owner)
        try:
            with inherited_execution_context(
                {
                    "database": str((ws / "research.db").resolve()),
                    "execution_id": eid,
                    "owner_token": owner,
                    "control_revision": ex["control_revision"],
                }
            ):
                with transaction(db.conn):
                    db.conn.execute(
                        "INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        ("g-sup", "missing_bridge", "Claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', now()),
                    )
                ectx = ExecutionContext(source="test", actor="tester", execution_id=eid)
                idea_v = eng._create_prospective_version(
                    kind="idea",
                    artifact_id="art-sup-idea",
                    contract_version=contract["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Idea Sup",
                        "gap_id": "g-sup",
                        "mechanism": "Mechanism S for superseded test",
                        "prediction": "Prediction S improves baseline accuracy",
                        "falsifier": "Falsified if delta <= 0 across runs",
                        "evidence_ids": ["e-1"],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ectx,
                    reason="idea",
                )
                from tests.framework.test_tree_pipeline_engine import _cross_family_reviewers

                revs = _cross_family_reviewers(db, [])
                eng._review_version(idea_v, stage="stage_3", exec_ctx=ectx, reviewers=revs)
                meth_v = eng._create_prospective_version(
                    kind="method",
                    artifact_id="art-sup-meth",
                    contract_version=contract["version_id"],
                    dependencies=(idea_v["version_id"],),
                    payload={"title": "Method Sup", "steps": ["Compare arms"], "validation": ["Paired delta"], "required_evidence": []},
                    exec_ctx=ectx,
                    reason="method",
                )
                eng._review_version(meth_v, stage="stage_4", exec_ctx=ectx, reviewers=revs)
                prop_v = eng._create_prospective_version(
                    kind="proposal",
                    artifact_id="art-sup-prop",
                    contract_version=contract["version_id"],
                    dependencies=(meth_v["version_id"],),
                    payload={
                        "title": "Proposal Sup",
                        "problem": "Contrast",
                        "gap": "No ablation",
                        "idea": "Mechanism S",
                        "method": ["Compare arms"],
                        "validation": ["Paired delta"],
                        "rq_coverage": {"rq-1": "direct"},
                        "claims": [{"section": "method", "text": "Grounded claim", "evidence_ids": []}],
                    },
                    exec_ctx=ectx,
                    reason="proposal",
                )
                eng._review_version(prop_v, stage="stage_5", exec_ctx=ectx, reviewers=revs)
                from edara.framework.policy.science import PolicyScienceService

                ps = PolicyScienceService(db.conn)
                ps.initialize()
                mandate = ps.ensure_mandate(contract["version_id"])
                with transaction(db.conn):
                    mandate = ps._save_mandate(
                        {
                            "active": True,
                            "authorization_scope": "research_preparation",
                            "target_stage": "experiment_plan",
                            "plan_proposal_version_id": prop_v["version_id"],
                            "allowed_actions": ["inspect", "author_artifact", "review_version", "prepare_resources", "implement_experiment", "verify_implementation", "conclude"],
                            "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
                            "topic_contract_version": contract["version_id"],
                        },
                        mandate["mandate_version"],
                    )
                plan_v = eng._create_prospective_version(
                    kind="experiment_plan",
                    artifact_id="art-sup-plan",
                    contract_version=contract["version_id"],
                    dependencies=(prop_v["version_id"],),
                    payload={
                        "proposal_version_id": prop_v["version_id"],
                        "mandate_version": mandate["mandate_version"],
                        "rq_ids": ["rq-1"],
                        "purpose": "exploratory",
                        "dataset_split_id": "split-dev-v1",
                        "objective": "Obj",
                        "hypothesis": "Hyp",
                        "alternative_explanations": [],
                        "conditions": ["a", "b"],
                        "falsification": "Fails if <= 0",
                        "independent_unit": "item",
                        "sampling_plan": "n=50",
                        "sample_size_rationale": "power",
                        "units": ["acc"],
                        "randomization": "seed",
                        "seeds": [0],
                        "protocol": [{"node_id": "n1", "kind": "compute", "purpose": "run", "dependencies": []}],
                        "analysis": {
                            "estimand": "delta",
                            "metrics": ["acc"],
                            "independent_unit": "item",
                            "aggregation": "mean",
                            "missing_rule": "error",
                            "uncertainty_method": "bootstrap",
                            "interpretation_rules": ["delta > 0"],
                        },
                        "resource_requirements": {},
                        "stop_conditions": ["done"],
                        "decision_rules": ["delta > 0"],
                    },
                    exec_ctx=ectx,
                    reason="plan",
                )
                br_idea = tree_store.insert_branch(
                    db.conn, branch_id="br-sup-idea", execution_id=eid, artifact_id="art-sup-idea", kind="idea", fork_reason="initial"
                )
                br_plan = tree_store.insert_branch(
                    db.conn,
                    branch_id="br-sup-plan",
                    execution_id=eid,
                    parent_branch_id=br_idea["branch_id"],
                    artifact_id="art-sup-plan",
                    kind="experiment_plan",
                    fork_reason="review_finding",
                )
                summary = build_world_state_summary(topic_contract_version=contract["version_id"])
                dep = compute_stage_dependency_digest(contract["version_id"], "sha-sup")
                tree_store.insert_checkpoint(
                    db.conn,
                    checkpoint_id="ckpt-sup-idea",
                    execution_id=eid,
                    branch_id=br_idea["branch_id"],
                    stage="stage_3",
                    stage_status="active",
                    version_id=idea_v["version_id"],
                    evidence_bundle_sha256="sha-sup",
                    stage_dependency_digest=dep,
                    world_state_summary=summary,
                )
                tree_store.insert_checkpoint(
                    db.conn,
                    checkpoint_id="ckpt-sup-plan",
                    execution_id=eid,
                    branch_id=br_plan["branch_id"],
                    stage="stage_5b",
                    stage_status="waiting_design",
                    version_id=plan_v["version_id"],
                    evidence_bundle_sha256="sha-sup",
                    stage_dependency_digest=dep,
                    world_state_summary=summary,
                )

                # Create pending needs_design preparation task bound to plan_v.
                with transaction(db.conn):
                    db.conn.execute(
                        "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("job-prep-src", "experiment", "implement_experiment", "experiment", "running", "{}", now()),
                    )
                rt.bind_job("job-prep-src", eid, parent_job_id=eid)
                task_id = exp_tasks.ensure(
                    db.conn,
                    {"job_id": "job-prep-src", "plan_version_id": plan_v["version_id"], "mandate_version": "mandate-1"},
                )
                outcome = {
                    "status": "needs_design",
                    "plan_version_id": plan_v["version_id"],
                    "source_job_id": "job-prep-src",
                    "reason": "Upstream idea flaw requires revision",
                    "design_task": {"question": "Revise upstream idea?", "required_outputs": ["new_idea"]},
                }
                exp_store.put(
                    db.conn,
                    "preparation_steps",
                    plan_v["version_id"],
                    "job-prep-src",
                    {"task_id": task_id, "action": "recover_saved_drafts", "outcome": outcome},
                )
                exp_tasks.transition(db.conn, task_id, "waiting", reason="design", outcome=outcome)

                # Before upstream reopen: design_tasks has 1 pending task, active_view shows 'waiting'.
                assert len(responsibility.design_tasks(db.conn, plan_v["version_id"], execution_id=eid)) == 1
                assert exp_tasks.active_view(db.conn)[0]["effective_state"] == "waiting"

                # Trigger upstream reopen fork -> dependency_repair calls resolve_superseded_design + supersede_scientific_work.
                trg = tree_store.insert_reopen_trigger(
                    db.conn,
                    execution_id=eid,
                    source_version_id=plan_v["version_id"],
                    target_version_id=idea_v["version_id"],
                    target_kind="idea",
                    trigger_kind="implementation_finding",
                    trigger_ref="impl-sup-1",
                    source_sha256="sha-impl",
                    affected_fields=["mechanism"],
                    failure_attribution="core_hypothesis",
                    empirically_validated=True,
                    actor="preparation",
                )
                forked = eng.fork_branch(
                    origin_branch_id=br_idea["branch_id"],
                    origin_version_id=idea_v["version_id"],
                    target_stage="stage_3",
                    target_kind="idea",
                    fork_reason="implementation_finding",
                    reopen_trigger_id=trg["trigger_id"],
                )
                assert forked["branch"]["lineage_id"] == br_idea["lineage_id"]

                # Deadlock cured: active_view reports effective_state='superseded', design_tasks is empty, task job superseded!
                view = exp_tasks.active_view(db.conn)
                assert view[0]["effective_state"] == "superseded"
                assert responsibility.design_tasks(db.conn, plan_v["version_id"], execution_id=eid) == []
                assert rt.supersession(task_id) is not None
                resolutions = exp_store.values(db.conn, "design_resolutions", plan_version_id=plan_v["version_id"])
                assert any(r["disposition"] == "superseded_by_upstream" for r in resolutions)
                assert tree_store.latest_checkpoint(db.conn, br_plan["branch_id"])["stage_status"] == "invalidated"
        finally:
            if eng._owner_token is not None:
                rt.release(eng._owner_token)
                eng._owner_token = None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. Wave 2: _LocalTreeWorkerManager Multithreaded SQLite Isolation & afork_branch Async Drain
# ---------------------------------------------------------------------------


def test_local_tree_worker_manager_multithreaded_sqlite_isolation(tmp_path, monkeypatch):
    """Wave 2: _LocalTreeWorkerManager.start() & resume_execution() isolate SQLite connections per worker thread."""
    ws, db, rt, svc = _init_db(tmp_path / "mgr")
    contract = _seed_contract(svc)
    from edara.framework.policy.science import EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, PolicyScienceService
    from edara.framework.policy.science_models import MandatePolicy

    ps = PolicyScienceService(db.conn)
    ps.initialize()
    mandate = ps.ensure_mandate(contract["version_id"])
    pol = MandatePolicy.model_validate({k: mandate[k] for k in MandatePolicy.model_fields if k in mandate}).model_dump(mode="json")
    pol.update(
        active=True,
        authorization_scope="full_research",
        target_stage="writing_ready",
        allowed_actions=list(dict.fromkeys([*mandate["allowed_actions"], *EXPERIMENT_ACTIONS])),
        allowed_artifact_kinds=list(dict.fromkeys([*mandate["allowed_artifact_kinds"], *EXPERIMENT_KINDS])),
    )
    with transaction(db.conn):
        ps._save_mandate({**pol, "topic_contract_version": contract["version_id"]}, mandate["mandate_version"])
    db.close()

    from tests.framework.test_tree_pipeline_engine import (
        CountingAdmissionRunner,
        CountingAuthorClient,
        CountingSearchClient,
        CountingVerifierClient,
        _cross_family_reviewers,
    )

    stage6_phase = {"count": 0}
    worker_thread_ids: list[int] = []
    orig_build = policy_runtime.build_tree_engine

    def offline_build_tree_engine(workspace, cfg=None, *, execution_id=None, stage_adapters=None):
        worker_thread_ids.append(threading.get_ident())
        eng = orig_build(workspace, cfg, execution_id=execution_id, stage_adapters=stage_adapters)
        eng.author_client = CountingAuthorClient(model_family="author-family")
        eng.fast_extract_client = eng.author_client
        eng.search_client = CountingSearchClient()
        eng.admission_runner = CountingAdmissionRunner(eng.db, evidence_per_paper=1)
        eng.verifier_client = CountingVerifierClient()
        eng.reviewers = _cross_family_reviewers(eng.db, [])

        async def s6_adapter(_eng, _ctx):
            stage6_phase["count"] += 1
            if stage6_phase["count"] == 1:
                return {"waiting_downstream": True}
            return {"outcome_disposition": "positive"}

        eng.stage_adapters["stage_6"] = s6_adapter
        return eng

    monkeypatch.setattr(policy_runtime, "build_tree_engine", offline_build_tree_engine)

    thread_errors: list[BaseException] = []
    orig_excepthook = threading.excepthook

    def _capture_thread_exc(args):
        thread_errors.append(args.exc_value)

    monkeypatch.setattr(threading, "excepthook", _capture_thread_exc)
    caller_tid = threading.get_ident()
    mgr = _LocalTreeWorkerManager()
    cfg = {
        "mode": "fake",
        "engine": "tree",
        "execution_profile": "rsi_closed_loop",
        "authorization_scope": "full_research",
        "min_papers": 4,
        "max_papers": 5,
        "initial_ideas": 4,
        "research_tree": {
            "protocol": "tree-pipeline/v2",
            "execution_profile": "rsi_closed_loop",
            "completion_target": "completed",
        },
    }

    started = mgr.start(ws, cfg, idempotency_key="worker-mgr-start-1")
    exec_id = started["execution_id"]
    t_start = mgr._threads[exec_id]
    t_start.join(timeout=15.0)
    assert not t_start.is_alive()
    assert not mgr.active(exec_id)
    assert thread_errors == [], f"Unexpected worker thread errors on start(): {thread_errors}"

    db_chk = Database(ws / "research.db")
    try:
        ex_wait = RuntimeService(db_chk.conn).get_execution(exec_id)
        assert ex_wait["status"] == "waiting"
        assert ex_wait["tree_status"] == "waiting_downstream"
    finally:
        db_chk.close()

    mgr.resume_execution(ws, ex_wait)
    t_resume = mgr._threads[exec_id]
    t_resume.join(timeout=15.0)
    assert not t_resume.is_alive()
    assert not mgr.active(exec_id)
    assert thread_errors == [], f"Unexpected worker thread errors on resume_execution(): {thread_errors}"
    assert any(tid != caller_tid for tid in worker_thread_ids)

    db_final = Database(ws / "research.db")
    try:
        ex_done = RuntimeService(db_final.conn).get_execution(exec_id)
        assert ex_done["status"] == "completed"
        assert ex_done["tree_status"] == "completed"
    finally:
        db_final.close()

    ledger = verify_ledger.verify_ledger(ws, full=True)
    assert ledger["ok"] is True, ledger["issues"]
    monkeypatch.setattr(threading, "excepthook", orig_excepthook)


def test_afork_branch_drains_inflight_tasks_in_arun_without_cancel_or_programming_error(tmp_path):
    """Wave 2: afork_branch() inside TreePipelineEngine.arun() drains _inflight_tasks cleanly without cancel or ProgrammingError."""
    ws, db, rt, svc = _init_db(tmp_path / "afork_drain")
    try:
        contract = _seed_contract(svc)
        from tests.framework.test_tree_pipeline_engine import CountingAuthorClient, _cross_family_reviewers

        s4_attempts = {"count": 0}
        draining_observed: list[str] = []
        post_drain_tree_status: list[str] = []
        settled: list[bool] = []
        spawned_tasks: list[asyncio.Task] = []

        async def s0(eng: TreePipelineEngine, _ctx: ExecutionContext):
            return {"contract": contract, "llm_calls": 1}

        async def s12(eng: TreePipelineEngine, _c: dict, _ctx: ExecutionContext):
            return {
                "evidence_bundle_sha256": digest(["afork-drain"]),
                "admitted_evidence_ids": ["e-1"],
                "contradictions": [],
                "llm_calls": 2,
            }

        async def s3(eng: TreePipelineEngine, ctx: dict):
            with transaction(eng.conn):
                eng.conn.execute(
                    "INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (f"g-drain-{ctx['branch']['branch_id']}", "missing_bridge", "Claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', now()),
                )
            ver = eng._create_prospective_version(
                kind="idea",
                artifact_id=ctx["branch"]["artifact_id"],
                contract_version=contract["version_id"],
                dependencies=(),
                payload={
                    "title": f"Drain Idea {ctx['branch']['branch_id']}",
                    "gap_id": f"g-drain-{ctx['branch']['branch_id']}",
                    "mechanism": f"Orthogonal mechanism for {ctx['branch']['branch_id']}",
                    "prediction": "Improves accuracy over baseline",
                    "falsifier": "Refuted if delta <= 0",
                    "evidence_ids": ["e-1"],
                    "rq_ids": ["rq-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="drain stage 3",
            )
            rev = await eng._areview_version(ver, stage="stage_3", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 2}

        async def s4(eng: TreePipelineEngine, ctx: dict):
            s4_attempts["count"] += 1
            idea_ver = ctx["idea"]
            ver = eng._create_prospective_version(
                kind="method",
                artifact_id=f"art-meth-drain-{s4_attempts['count']}",
                contract_version=contract["version_id"],
                dependencies=(idea_ver["version_id"],),
                payload={
                    "title": f"Drain Method {s4_attempts['count']}",
                    "steps": ["Compare arms"],
                    "validation": ["Paired delta"],
                    "required_evidence": ["e-1"],
                },
                exec_ctx=ctx["execution_context"],
                reason="drain stage 4",
            )
            if s4_attempts["count"] == 1:
                op_svc, prepared = _prepare(eng.db, "op-afork-inflight-1", "job-afork-inflight-1")
                op_svc.claim("op-afork-inflight-1")

                async def _inflight_http_task():
                    await asyncio.sleep(0.05)
                    state_mid = eng.runtime.get_execution(eng.execution_id)
                    draining_observed.append(state_mid["tree_status"])
                    op_svc.capture_raw("op-afork-inflight-1", 1, _raw(prepared, content='{"answer":"drained-ok"}'))
                    settled.append(True)

                task = asyncio.create_task(_inflight_http_task())
                eng._inflight_tasks.add(task)
                spawned_tasks.append(task)
                return {
                    "version": ver,
                    "review": {
                        "bundle_id": f"b-drain-{ver['version_id']}",
                        "status": "fail",
                        "routing_summary": {
                            "priority_action": "upstream_change",
                            "blockers": [
                                {
                                    "action": "upstream_change",
                                    "responsible_version": idea_ver["version_id"],
                                    "affected_fields": ["mechanism"],
                                    "reason": "Upstream idea requires revision after concurrent check.",
                                }
                            ],
                        },
                    },
                    "llm_calls": 1,
                }
            # On reopened branch after afork_branch finishes, tree_status has returned to 'active'.
            post_drain_tree_status.append(eng.runtime.get_execution(eng.execution_id)["tree_status"])
            rev = await eng._areview_version(ver, stage="stage_4", exec_ctx=ctx["execution_context"])
            return {"version": ver, "review": rev, "llm_calls": 1}

        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
            author_client=CountingAuthorClient(),
            reviewers=_cross_family_reviewers(db, []),
            stage_adapters={"stage_0": s0, "stage_1_2": s12, "stage_3": s3, "stage_4": s4},
        )
        res = asyncio.run(eng.arun(idempotency_key="afork-drain-arun-1"))
        assert res["status"] == "plan_reviewed"
        assert s4_attempts["count"] == 2
        assert settled == [True]
        assert len(spawned_tasks) == 1 and not spawned_tasks[0].cancelled()
        assert draining_observed == ["draining_backtrack"]
        assert post_drain_tree_status == ["active"]
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE transport_status='outcome_unknown'")["n"] == 0
    finally:
        db.close()
