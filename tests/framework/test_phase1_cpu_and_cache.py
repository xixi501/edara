"""Phase 1 Track A unit tests and §7.3 Gate #1 micro-benchmarks."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.metadata
import json
import sqlite3
import subprocess
import sys
import time
from types import MappingProxyType

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.read_scope import (
    StateProjectionCache,
    freeze_value,
    frozen_read,
    memoized_read,
    read_scope,
    state_projection_cache,
)
from edara.framework.execution.shared_capacity import AsyncAccountLimiter, defaults_for_configs
from edara.framework.execution.store import canonical, digest, now
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.p1a.parser import DoclingParser, FixtureParser
from edara.framework.policy.tree_store import ensure_tree_schema, insert_branch, insert_checkpoint
from edara.framework.policy.verify_ledger import verify_connection
from edara.framework.research.service import ResearchService
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_ui_server import _workspace


def _installed_manifest():
    return {
        "docling_version": "2.113.0",
        "python": sys.version.split()[0],
        "packages": {
            d.metadata["Name"].lower().replace("_", "-"): d.version
            for d in importlib.metadata.distributions()
        },
        "files": [{"path": "weights.bin", "sha256": hashlib.sha256(b"fixture-weights").hexdigest()}],
    }


def _build_live_seek_db(tmp_path, monkeypatch):
    from edara.framework.execution.store import initialize as ensure_r2
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    db = Database(workspace / "research.db")
    ensure_r2(db.conn)
    ResearchService(db.conn).initialize()
    ensure_tree_schema(db.conn)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-only-fixture")
    contract = OutputContract(
        role="fixture",
        semantic_validator="fixture/v1",
        schema={
            "type": "object",
            "properties": {"action": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["action", "reason"],
            "additionalProperties": False,
        },
    )
    offers = [
        {"offer_id": "offer-seek", "action": "seek_evidence", "summary": "Bounded seek step"},
        {"offer_id": "offer-conclude", "action": "conclude", "summary": "Bounded conclude step"},
    ]
    selections = [
        {"action": "seek_evidence", "reason": "Resolve bounded seek step."},
        {"action": "conclude", "reason": "Resolve bounded conclude step."},
    ]

    async def send(prepared, configured):
        idx = len(sent)
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(selections[idx], ensure_ascii=False))

    sent = []
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    call_records = []
    with execution_scope(db, kind="tree", budget_microusd=100_000, config={"mode": "live", "engine": "tree"}) as execution:
        exec_id = execution["execution_id"]
        client = LiveModelClient(db, profile, budget_microusd=100_000, phase="policy")
        for idx, (offer, sel) in enumerate(zip(offers, selections)):
            job_id = f"job-dec-{idx}"
            obs = {"step": idx, "action": sel["action"]}
            payload = {"offer": offer, "observation": obs}
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                (job_id, "", "policy", "policy", "running", json.dumps(payload), now()),
            )
            db.conn.commit()
            result = client.complete_json("Select bounded step.", json.dumps(obs), job_id=job_id, kind="policy_selection", output_contract=contract)
            assert result == sel
            call_records.append({"call_id": client.last_call_id, "job_id": job_id, "offer": offer, "observation": obs, "selection": sel})
        branch_id = "branch-root"
        insert_branch(
            db.conn,
            branch_id=branch_id,
            execution_id=exec_id,
            artifact_id="art-root",
            kind="idea",
            fork_reason="initial",
        )
    return db, branch_id, exec_id, call_records


def _commit_all_selection_receipts(db, call_records):
    operations = OperationService(db.conn)
    committed = []
    for rec in call_records:
        receipt = operations.commit_receipt(
            rec["call_id"],
            job_id=rec["job_id"],
            selection=rec["selection"],
            offer=rec["offer"],
            observation=rec["observation"],
        )
        committed.append(receipt)
    return committed


def _append_synthetic_steps(db, branch_id: str, exec_id: str, total_steps: int):
    existing = db.fetchone("SELECT COUNT(*) n FROM research_tree_checkpoints")["n"]
    parent_ckpt = None
    summary = {"topic_contract_version": "c1", "admitted_evidence_ids": ["ev-1"]}
    for idx in range(existing + 1, total_steps + 1):
        ckpt_id = f"ckpt-synth-{idx}"
        insert_checkpoint(
            db.conn,
            checkpoint_id=ckpt_id,
            execution_id=exec_id,
            branch_id=branch_id,
            parent_checkpoint_id=parent_ckpt,
            stage="stage_3",
            stage_status="completed",
            stage_dependency_digest=f"dep-{idx}",
            world_state_summary=summary,
        )
        parent_ckpt = ckpt_id


def test_commit_receipt_and_o1_run_requirements_gate1_benchmark(tmp_path, monkeypatch):
    db_5, branch_5, exec_5, calls_5 = _build_live_seek_db(tmp_path / "run5", monkeypatch)
    try:
        committed_5 = _commit_all_selection_receipts(db_5, calls_5)
        assert len(committed_5) == 2
        op = OperationService(db_5.conn).get(committed_5[0]["operation_id"])
        assert op["verified_receipt_sha256"] == committed_5[0]["verified_receipt_sha256"]
        assert OperationService(db_5.conn).commit_receipt(
            committed_5[0]["operation_id"],
            job_id=committed_5[0]["job_id"],
        )["verified_receipt_sha256"] == committed_5[0]["verified_receipt_sha256"]

        _append_synthetic_steps(db_5, branch_5, exec_5, 5)
        db_5.conn.execute("PRAGMA query_only=ON")

        times_5 = []
        for _ in range(3):
            t0 = time.perf_counter()
            report_5 = verify_connection(db_5.conn, full=False)
            times_5.append((time.perf_counter() - t0) * 1000.0)
        t_5_ms = sorted(times_5)[1]
        assert report_5["ok"] and report_5["summary"]["tree_checkpoints"] == 5

        report_5_full = verify_connection(db_5.conn, full=True)
        assert report_5_full["ok"] and report_5_full["summary"]["tree_checkpoints"] == 5
    finally:
        db_5.close()

    db_50, branch_50, exec_50, calls_50 = _build_live_seek_db(tmp_path / "run50", monkeypatch)
    try:
        _commit_all_selection_receipts(db_50, calls_50)
        _append_synthetic_steps(db_50, branch_50, exec_50, 50)
        db_50.conn.execute("PRAGMA query_only=ON")

        times_50 = []
        for _ in range(3):
            t0 = time.perf_counter()
            report_50 = verify_connection(db_50.conn, full=False)
            times_50.append((time.perf_counter() - t0) * 1000.0)
        t_50_ms = sorted(times_50)[1]
        assert report_50["ok"] and report_50["summary"]["tree_checkpoints"] == 50
        assert t_50_ms < 50.0, f"50-checkpoint verify_connection took {t_50_ms:.2f} ms"
        assert t_50_ms < max(t_5_ms * 3.0, 5.0), f"t_50={t_50_ms:.2f}ms vs t_5={t_5_ms:.2f}ms"
    finally:
        db_50.close()


def test_commit_receipt_rejects_selection_mismatch_and_tamper(tmp_path, monkeypatch):
    db, branch_id, exec_id, call_records = _build_live_seek_db(tmp_path, monkeypatch)
    try:
        rec = call_records[0]
        operations = OperationService(db.conn)
        with pytest.raises(FrameworkError) as mismatch:
            operations.commit_receipt(rec["call_id"], job_id=rec["job_id"], selection={"offer_id": "forged"})
        assert mismatch.value.code == "operation_receipt_invalid"

        _commit_all_selection_receipts(db, call_records)
        _append_synthetic_steps(db, branch_id, exec_id, 2)
        insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-bad",
            execution_id=exec_id,
            branch_id=branch_id,
            parent_checkpoint_id="ckpt-synth-2",
            stage="stage_3",
            stage_status="completed",
            stage_dependency_digest="dep-bad",
            world_state_summary={"pad": "x" * 20_000},
        )
        refused = verify_connection(db.conn, full=False)
        assert not refused["ok"] and any(i["code"] == "world_state_summary_oversized" for i in refused["issues"])
    finally:
        db.close()


def test_docling_parser_cache_first_and_memoized_verification(tmp_path, monkeypatch):
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "weights.bin").write_bytes(b"fixture-weights")
    manifest = _installed_manifest()
    manifest_path = resources / "resource-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    resources_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    parser = DoclingParser(sys.executable, resources, tmp_path / "ws1", resources_sha256)
    pdf1 = b"%PDF-1.4 sample document one %%EOF"
    pdf2 = b"%PDF-1.4 sample document two %%EOF"
    fixture_doc = FixtureParser({pdf1: "Page one content", pdf2: "Page two content"})

    subproc_calls = []
    orig_run = subprocess.run

    def spy_run(*args, **kwargs):
        subproc_calls.append(args[0])
        return orig_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)

    convert_calls = []

    def fake_convert(self, raw, identity, cached):
        convert_calls.append(cached)
        doc = fixture_doc.parse(raw).model_copy(update={"parser": self.identity})
        cached.write_bytes(doc.model_dump_json().encode("utf-8"))
        return doc

    monkeypatch.setattr(DoclingParser, "_convert", fake_convert)

    # Cold parse #1: verifies resources + environment (1 subprocess spawn) and converts.
    res1 = parser.parse(pdf1)
    assert res1.text == "Page one content"
    assert len(subproc_calls) == 1
    assert len(convert_calls) == 1

    # Cold parse #2 with new DoclingParser on same env/resources: memoized _verify_environment -> 0 new subprocesses!
    parser_b = DoclingParser(sys.executable, resources, tmp_path / "ws2", resources_sha256)
    res2 = parser_b.parse(pdf2)
    assert res2.text == "Page two content"
    assert len(subproc_calls) == 1
    assert len(convert_calls) == 2

    # Warm cache hit on parser: 0 subprocesses, 0 _verify_resources, 0 _verify_environment, < 10 ms!
    monkeypatch.setattr(DoclingParser, "_verify_resources", lambda *a: (_ for _ in ()).throw(AssertionError("must not verify resources on cache hit")))
    monkeypatch.setattr(DoclingParser, "_verify_environment", lambda *a: (_ for _ in ()).throw(AssertionError("must not verify env on cache hit")))
    t0 = time.perf_counter()
    hit = parser.parse(pdf1)
    hit_ms = (time.perf_counter() - t0) * 1000.0
    assert hit == res1
    assert len(subproc_calls) == 1
    assert len(convert_calls) == 2
    assert hit_ms < 10.0, f"Cache hit took {hit_ms:.2f} ms"


def test_state_projection_cache_zero_deepcopy_and_snapshot_isolation(tmp_path, monkeypatch):
    cache = StateProjectionCache(max_entries=4)
    db_path = tmp_path / "proj.db"
    c1 = sqlite3.connect(db_path)
    c1.execute("PRAGMA journal_mode=WAL")
    c1.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, label TEXT)")
    c1.execute("INSERT INTO items VALUES(1, 'alpha')")
    c1.commit()
    c2 = sqlite3.connect(db_path)

    deepcopy_calls = []
    orig_deepcopy = copy.deepcopy

    def spy_deepcopy(val, *args, **kwargs):
        deepcopy_calls.append(val)
        return orig_deepcopy(val, *args, **kwargs)

    monkeypatch.setattr(copy, "deepcopy", spy_deepcopy)
    monkeypatch.setattr("edara.framework.execution.read_scope.state_projection_cache", cache)

    computes = []

    @frozen_read
    def project(conn, tag="v"):
        computes.append((id(conn), tag))
        rows = conn.execute("SELECT id, label FROM items ORDER BY id").fetchall()
        return {"tag": tag, "items": [{"id": r[0], "label": r[1]} for r in rows]}

    # 1. Cold compute returns frozen MappingProxyType / tuple with 0 deepcopy.
    v1 = project(c1)
    assert isinstance(v1, MappingProxyType)
    assert isinstance(v1["items"], tuple)
    assert isinstance(v1["items"][0], MappingProxyType)
    assert v1["items"][0]["label"] == "alpha"
    with pytest.raises(TypeError):
        v1["tag"] = "mutated"
    assert len(computes) == 1
    assert len(deepcopy_calls) == 0

    # 2. Cross-connection clean hit on c2 shares the snapshot with 0 compute and 0 deepcopy.
    v2 = project(c2)
    assert v2 is v1
    assert len(computes) == 1
    assert len(deepcopy_calls) == 0

    # 3. Local uncommitted mutation on c1 does NOT poison or discard c2's clean cache entry!
    c1.execute("BEGIN")
    c1.execute("INSERT INTO items VALUES(2, 'dirty')")
    dirty = project(c1)
    assert len(dirty["items"]) == 2
    assert len(computes) == 2
    # c2 still hits clean committed snapshot!
    assert project(c2) is v1
    assert len(computes) == 2
    c1.rollback()

    # 4. After c1 commits a real change, c1, c2, and fresh c3 all observe the new data.
    c1.execute("INSERT INTO items VALUES(2, 'beta')")
    c1.commit()
    v1_new = project(c1)
    assert [row["label"] for row in v1_new["items"]] == ["alpha", "beta"]
    assert [row["label"] for row in project(c2)["items"]] == ["alpha", "beta"]
    c3 = sqlite3.connect(db_path)
    assert [row["label"] for row in project(c3)["items"]] == ["alpha", "beta"]
    assert len(deepcopy_calls) == 0
    c1.close()
    c2.close()
    c3.close()


def test_async_account_limiter_concurrency_aimd_and_recovery():
    now_t = [100.0]
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        now_t[0] += seconds

    limiter = AsyncAccountLimiter(
        default_capacity=6,
        default_cooldown_seconds=2.0,
        recovery_successes=2,
        clock=lambda: now_t[0],
        sleep=fake_sleep,
    )

    async def exercise():
        active = 0
        peak = 0

        async def worker():
            nonlocal active, peak
            async with limiter.acquire("acct-main"):
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(*(worker() for _ in range(12)))
        assert peak == 6

        # Simulate 429 with Retry-After: halves 6 -> 3, then 3 -> 1.
        s1 = limiter.record_rate_limit("acct-main", retry_after="0.25")
        assert s1["limit"] == 3 and s1["cooldown_remaining"] == pytest.approx(0.25)
        async with limiter.acquire("acct-main"):
            pass
        assert sleeps == [pytest.approx(0.25)]
        assert now_t[0] == pytest.approx(100.25)

        s2 = limiter.record_rate_limit("acct-main", retry_after=0)
        assert s2["limit"] == 1

        # Gradual additive recovery: every 2 consecutive successes raises limit by 1 up to 6.
        for expected in (1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6):
            assert limiter.record_success("acct-main")["limit"] == expected

    asyncio.run(exercise())


def test_default_account_capacity_is_six():
    manifest = defaults_for_configs(
        {
            "model_config": {
                "profile_id": "p",
                "model": "m",
                "account_id": "main",
                "base_url": "https://api.example.invalid/v1/",
                "credential_env": "TEST_API_KEY",
            },
            "experiment": {"endpoint": "unix:///var/run/docker.sock"},
        }
    )
    assert manifest["accounts"][0]["capacity"] == 6


def test_state_projection_cache_lru_eviction_and_read_scope_isolation(tmp_path, monkeypatch):
    cache = StateProjectionCache(max_entries=2)
    monkeypatch.setattr("edara.framework.execution.read_scope.state_projection_cache", cache)
    db_path = tmp_path / "lru.db"
    c1 = sqlite3.connect(db_path)
    c1.execute("CREATE TABLE t(k TEXT, v INTEGER)")
    c1.execute("INSERT INTO t VALUES('a', 1), ('b', 2), ('c', 3)")
    c1.commit()
    c2 = sqlite3.connect(db_path)

    @frozen_read
    def read_key(conn, key):
        return {"k": key, "v": conn.execute("SELECT v FROM t WHERE k=?", (key,)).fetchone()[0]}

    @memoized_read
    def mutable_read(conn):
        return {"rows": [r[0] for r in conn.execute("SELECT k FROM t ORDER BY k").fetchall()]}

    assert read_key(c1, "a")["v"] == 1
    assert read_key(c1, "b")["v"] == 2
    assert read_key(c1, "c")["v"] == 3  # Evicts 'a' from 2-entry LRU.
    assert cache.hits == 0 and cache.misses == 3
    assert read_key(c1, "c")["v"] == 3
    assert cache.hits == 1

    # Local write inside read_scope disables local _ReadScope reuse without discarding c2's clean cache.
    with read_scope(c1):
        assert mutable_read(c1) == {"rows": ["a", "b", "c"]}
        c1.execute("INSERT INTO t VALUES('d', 4)")
        assert mutable_read(c1) == {"rows": ["a", "b", "c", "d"]}
        assert read_key(c2, "c")["v"] == 3
        assert cache.hits == 2
        c1.rollback()

    cache.invalidate(str(db_path))
    assert read_key(c2, "c")["v"] == 3
    assert cache.misses == 4
    c1.close()
    c2.close()


def test_async_account_limiter_validation_and_default_cooldown():
    with pytest.raises(FrameworkError):
        AsyncAccountLimiter(default_capacity=0)
    with pytest.raises(FrameworkError):
        AsyncAccountLimiter(default_cooldown_seconds=-1)
    with pytest.raises(FrameworkError):
        AsyncAccountLimiter(recovery_successes=0)

    now_t = [50.0]
    limiter = AsyncAccountLimiter(default_capacity=4, default_cooldown_seconds=3.5, clock=lambda: now_t[0])
    s = limiter.record_rate_limit("acct-default")
    assert s["limit"] == 2
    assert s["cooldown_remaining"] == pytest.approx(3.5)
    assert limiter.configure("acct-default", capacity=2)["max_capacity"] == 2
    assert limiter.state("acct-default")["limit"] == 2


def test_frozen_read_in_transaction_and_stable_read_scope_never_poison_cross_connection_cache(tmp_path, monkeypatch):
    cache = StateProjectionCache(max_entries=8)
    monkeypatch.setattr("edara.framework.execution.read_scope.state_projection_cache", cache)
    db_path = tmp_path / "dirty_scope.db"
    c1 = sqlite3.connect(db_path)
    c1.execute("PRAGMA journal_mode=WAL")
    c1.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v INTEGER)")
    c1.execute("INSERT INTO kv VALUES('x', 1)")
    c1.commit()
    c2 = sqlite3.connect(db_path)

    computes = []

    @frozen_read
    def read_kv(conn, key="x"):
        computes.append((id(conn), key))
        val = conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()[0]
        return {"k": key, "v": val}

    try:
        # Uncommitted UPDATE on c1 followed by read_scope(c1, stable_transaction=True)
        # must memoize only within local _ReadScope and NEVER poison StateProjectionCache.
        c1.execute("BEGIN")
        c1.execute("UPDATE kv SET v=9999 WHERE k='x'")
        assert c1.in_transaction

        with read_scope(c1, stable_transaction=True):
            d1 = read_kv(c1)
            d2 = read_kv(c1)
            assert isinstance(d1, MappingProxyType)
            assert d1["v"] == 9999 and d2["v"] == 9999
            assert len(computes) == 1  # Local _ReadScope still memoizes within scope.
            assert cache.hits == 0 and cache.misses == 0

            clean = read_kv(c2)
            assert clean["v"] == 1
            assert cache.misses == 1
            assert read_kv(c2) is clean
            assert cache.hits == 1

        c1.rollback()
        assert not c1.in_transaction
        assert read_kv(c1)["v"] == 1

        # Direct StateProjectionCache.get_or_compute while in_transaction must also bypass cache.
        c1.execute("BEGIN")
        c1.execute("UPDATE kv SET v=7777 WHERE k='x'")
        direct = cache.get_or_compute(c1, "direct.read_kv", "scope", "args", lambda: {"v": 7777}, allow_cache=True)
        assert direct["v"] == 7777
        assert read_kv(c2)["v"] == 1
        c1.rollback()
    finally:
        c1.close()
        c2.close()


def test_commit_receipt_without_offer_falls_back_to_verify_selected_packet_and_rejects_offer_recommit(
    tmp_path, monkeypatch
):
    db, _, _, call_records = _build_live_seek_db(tmp_path, monkeypatch)
    try:
        seek_rec, conclude_rec = call_records[0], call_records[1]
        operations = OperationService(db.conn)

        incomplete_receipt = operations.commit_receipt(seek_rec["call_id"], job_id=seek_rec["job_id"])
        assert "offer_sha256" not in incomplete_receipt

        # Re-committing with offer/observation after an offer-less commit must be rejected.
        with pytest.raises(FrameworkError) as conflict:
            operations.commit_receipt(
                seek_rec["call_id"],
                job_id=seek_rec["job_id"],
                offer=seek_rec["offer"],
                observation=seek_rec["observation"],
            )
        assert conflict.value.code == "operation_receipt_invalid"

        full_receipt = operations.commit_receipt(
            conclude_rec["call_id"],
            job_id=conclude_rec["job_id"],
            selection=conclude_rec["selection"],
            offer=conclude_rec["offer"],
            observation=conclude_rec["observation"],
        )
        assert "offer_sha256" in full_receipt
        assert operations.verify_receipt(seek_rec["call_id"], seek_rec["job_id"])["result"] == seek_rec["selection"]
        assert operations.verify_receipt(conclude_rec["call_id"], conclude_rec["job_id"])["result"] == conclude_rec["selection"]
    finally:
        db.close()


def test_async_account_limiter_configure_raises_actual_concurrency_immediately():
    limiter = AsyncAccountLimiter(default_capacity=6, default_cooldown_seconds=1.0, recovery_successes=2)

    async def exercise():
        async with limiter.acquire("acct-grow"):
            pass
        configured = limiter.configure("acct-grow", capacity=10)
        assert configured["max_capacity"] == 10
        assert configured["limit"] == 10

        active = 0
        peak = 0
        reached_ten = asyncio.Event()

        async def worker():
            nonlocal active, peak
            async with limiter.acquire("acct-grow"):
                active += 1
                peak = max(peak, active)
                if active == 10:
                    reached_ten.set()
                await asyncio.sleep(0.02)
                active -= 1

        await asyncio.gather(*(worker() for _ in range(10)))
        assert reached_ten.is_set()
        assert peak == 10

        # Backed-off account preserves AIMD limit until record_success recovers to new max_capacity.
        async with limiter.acquire("acct-aimd"):
            pass
        assert limiter.record_rate_limit("acct-aimd", retry_after=0)["limit"] == 3
        aimd_cfg = limiter.configure("acct-aimd", capacity=10)
        assert aimd_cfg["max_capacity"] == 10 and aimd_cfg["limit"] == 3
        for _ in range(14):
            limiter.record_success("acct-aimd")
        assert limiter.state("acct-aimd")["limit"] == 10

        active_aimd = 0
        peak_aimd = 0

        async def worker_aimd():
            nonlocal active_aimd, peak_aimd
            async with limiter.acquire("acct-aimd"):
                active_aimd += 1
                peak_aimd = max(peak_aimd, active_aimd)
                await asyncio.sleep(0.02)
                active_aimd -= 1

        await asyncio.gather(*(worker_aimd() for _ in range(10)))
        assert peak_aimd == 10

    asyncio.run(exercise())


def test_docling_parser_corrupt_or_empty_cache_raises_parser_cache_invalid(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "weights.bin").write_bytes(b"fixture-weights")
    manifest_path = resources / "resource-manifest.json"
    manifest_path.write_text(json.dumps(_installed_manifest()), encoding="utf-8")
    resources_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    parser = DoclingParser(sys.executable, resources, tmp_path / "ws_corrupt", resources_sha256)
    raw = b"%PDF-1.4 corrupt cache fixture %%EOF"
    identity = parser.identity.model_dump(mode="json")
    key = hashlib.sha256(raw + json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()
    cached = parser.root / f"{key}.json"

    for bad_payload in (b"{corrupt json", b"", b'{"text": "missing required fields"}'):
        cached.write_bytes(bad_payload)
        with pytest.raises(FrameworkError) as exc:
            parser.parse(raw)
        assert exc.value.code == "parser_cache_invalid"
