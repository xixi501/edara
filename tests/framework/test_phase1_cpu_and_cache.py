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
from edara.framework.execution.operations import OperationService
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
from edara.framework.p1a.parser import DoclingParser, FixtureParser
from edara.framework.p1b.search import ArxivSearchClient
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science import PolicyScienceService
import edara.framework.policy.selection_packet as selection_packet_mod
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offer_integration import prepare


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
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-only-fixture")
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Search results</title></feed>'

    def http(request):
        return httpx.Response(200, content=atom, request=request)

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "offers" not in packet:
            response = {"verdict": "approve", "reason": "Approved bounded fixture."}
        else:
            requirements = packet["observation"]["run_requirements"]
            if not requirements["search_completed"]:
                offer = next(o for o in packet["offers"] if o["action"] == "seek_evidence" and o["enabled"])
                problem = next(key for key, ref in packet["references"].items() if ref["kind"] == "problem")
                task = {
                    "problem_refs": [problem],
                    "expected_information": "Check bounded supplementary metadata.",
                    "approach": "Read bounded supplementary metadata.",
                    "queries": ["reserve allocation missed demand"],
                    "max_results": 2,
                }
            else:
                offer = next(
                    o for o in packet["offers"]
                    if o["action"] == "conclude" and o["operation"] == "inconclusive" and o["enabled"]
                )
                search = next(key for key, ref in packet["references"].items() if ref["kind"] == "search")
                task = {
                    "scope": "Only the completed bounded search is covered.",
                    "limitations": ["No references returned."],
                    "alternatives": ["Request source material."],
                    "search_dispositions": [
                        {
                            "search_ref": search,
                            "outcome": "no_hits",
                            "reason": "The bounded Atom response returned zero hits.",
                            "source_refs": [],
                        }
                    ],
                }
            response = {"offer_id": offer["offer_id"], "reason": "Resolve search step.", "research_task": task}
        return _raw(prepared, content=json.dumps(response, ensure_ascii=False))

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    model = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy"))
    search = ArxivSearchClient(transport=httpx.MockTransport(http), min_interval_seconds=0)
    result = PolicyLoop(
        db.path.parent,
        model,
        Dispatcher(db.path.parent, mode="live", scout_search=search),
        mode="live",
        audit_model=model,
        budget_microusd=100_000,
        config={"policy_model_config": profile.model_dump(mode="json")},
    ).run()
    assert result["status"] == "inconclusive"
    mandate = PolicyScienceService(db.conn).mandate()
    return db, mandate


def _commit_all_selection_receipts(db):
    operations = OperationService(db.conn)
    steps = db.fetchall("SELECT * FROM policy_steps WHERE action IN ('seek_evidence','conclude') ORDER BY rowid")
    committed = []
    for step in steps:
        decision_job = db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],))
        origin = json.loads(decision_job["payload"])
        offer = json.loads(step["offer_json"])
        selection = json.loads(step["selection_json"])
        call = db.fetchone(
            "SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'",
            (decision_job["job_id"],),
        )
        receipt = operations.commit_receipt(
            call["call_id"],
            job_id=decision_job["job_id"],
            selection=selection,
            offer=offer,
            observation=origin["observation"],
            repair_error=origin.get("repair_error"),
        )
        committed.append(receipt)
    return committed


def _append_synthetic_steps(db, total_steps: int):
    existing = db.fetchone("SELECT COUNT(*) n FROM policy_steps")["n"]
    template = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='seek_evidence' ORDER BY rowid LIMIT 1"))
    run_id = template["policy_run_id"]
    exec_id = db.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (run_id,))["execution_id"]
    big_obs = json.dumps({"observation": {"padding": ["x" * 2048 for _ in range(8)]}})
    for idx in range(existing + 1, total_steps + 1):
        step_id = f"step-synth-{idx}"
        dec_job = f"job-dec-synth-{idx}"
        act_job = f"job-act-synth-{idx}"
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at,execution_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (dec_job, "", "policy", "policy", "done", big_obs, "{}", now(), exec_id),
        )
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at,execution_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (act_job, "", "policy_author_idea", "policy_dispatch", "done", "{}", "{}", now(), exec_id),
        )
        db.execute(
            "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,decision_job_id,action_job_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (step_id, run_id, idx, f"synth-{idx}", hashlib.sha256(big_obs.encode()).hexdigest(),
             "author_artifact", '{"action":"author_artifact"}', "done", dec_job, act_job, now()),
        )
    db.conn.commit()


def test_commit_receipt_and_o1_run_requirements_gate1_benchmark(tmp_path, monkeypatch):
    db_5, mandate_5 = _build_live_seek_db(tmp_path / "run5", monkeypatch)
    try:
        committed_5 = _commit_all_selection_receipts(db_5)
        assert len(committed_5) == 2
        op = OperationService(db_5.conn).get(committed_5[0]["operation_id"])
        assert op["verified_receipt_sha256"] == committed_5[0]["verified_receipt_sha256"]
        # Idempotent re-commit returns exact same receipt.
        assert OperationService(db_5.conn).commit_receipt(
            committed_5[0]["operation_id"],
            job_id=committed_5[0]["job_id"],
        )["verified_receipt_sha256"] == committed_5[0]["verified_receipt_sha256"]

        _append_synthetic_steps(db_5, 5)
        db_5.conn.execute("PRAGMA query_only=ON")

        verify_calls = []
        orig_verify = selection_packet_mod.verify_selected_packet

        def spy_verify(*args, **kwargs):
            verify_calls.append(1)
            return orig_verify(*args, **kwargs)

        monkeypatch.setattr(selection_packet_mod, "verify_selected_packet", spy_verify)

        # Warm/fresh snapshot check: verified_receipt_sha256 skips verify_selected_packet.
        times_5 = []
        for _ in range(3):
            t0 = time.perf_counter()
            proof_5 = completion(db_5.conn, mandate_5, mode="live")
            times_5.append((time.perf_counter() - t0) * 1000.0)
        t_5_ms = sorted(times_5)[1]
        assert proof_5["completed"]
        assert len(verify_calls) == 0

        # full_verify=True still executes verify_selected_packet (verify-ledger --full path).
        proof_5_full = completion(db_5.conn, mandate_5, mode="live", full_verify=True)
        assert proof_5_full == proof_5
        assert len(verify_calls) == 2
    finally:
        db_5.close()

    db_50, mandate_50 = _build_live_seek_db(tmp_path / "run50", monkeypatch)
    try:
        _commit_all_selection_receipts(db_50)
        _append_synthetic_steps(db_50, 50)
        db_50.conn.execute("PRAGMA query_only=ON")

        verify_calls_50 = []
        monkeypatch.setattr(
            selection_packet_mod,
            "verify_selected_packet",
            lambda *a, **kw: verify_calls_50.append(1),
        )
        times_50 = []
        for _ in range(3):
            t0 = time.perf_counter()
            proof_50 = completion(db_50.conn, mandate_50, mode="live")
            times_50.append((time.perf_counter() - t0) * 1000.0)
        t_50_ms = sorted(times_50)[1]
        assert proof_50["completed"]
        assert len(verify_calls_50) == 0
        # §7.3 Gate #1: 50-step single-step projection < 50 ms and N=50 / N=5 < 2x.
        assert t_50_ms < 50.0, f"50-step completion took {t_50_ms:.2f} ms"
        assert t_50_ms < t_5_ms * 2.0, f"t_50={t_50_ms:.2f}ms vs t_5={t_5_ms:.2f}ms"
    finally:
        db_50.close()


def test_commit_receipt_rejects_selection_mismatch_and_tamper(tmp_path, monkeypatch):
    db, mandate = _build_live_seek_db(tmp_path, monkeypatch)
    try:
        step = dict(db.fetchone("SELECT * FROM policy_steps WHERE action='seek_evidence'"))
        decision_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["decision_job_id"],)))
        call = db.fetchone("SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'", (decision_job["job_id"],))
        operations = OperationService(db.conn)
        with pytest.raises(FrameworkError) as mismatch:
            operations.commit_receipt(call["call_id"], job_id=decision_job["job_id"], selection={"offer_id": "forged"})
        assert mismatch.value.code == "operation_receipt_invalid"

        _commit_all_selection_receipts(db)
        # Tampering offer_json summary after commit must fail O(1) offer_sha256 check.
        db.conn.execute("SAVEPOINT tamper")
        changed = json.loads(step["offer_json"])
        changed["summary"] += " tampered"
        db.execute("UPDATE policy_steps SET offer_json=? WHERE step_id=?", (json.dumps(changed), step["step_id"]))
        refused = completion(db.conn, mandate, mode="live")
        assert not refused["search_completed"] and not refused["completed"]
        db.conn.execute("ROLLBACK TO tamper")
        db.conn.execute("RELEASE tamper")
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
    db, mandate = _build_live_seek_db(tmp_path, monkeypatch)
    try:
        steps = [dict(r) for r in db.fetchall("SELECT * FROM policy_steps WHERE action IN ('seek_evidence','conclude') ORDER BY rowid")]
        seek_step = next(s for s in steps if s["action"] == "seek_evidence")
        conclude_step = next(s for s in steps if s["action"] == "conclude")
        operations = OperationService(db.conn)

        seek_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (seek_step["decision_job_id"],)))
        seek_origin = json.loads(seek_job["payload"])
        seek_call = db.fetchone("SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'", (seek_job["job_id"],))
        incomplete_receipt = operations.commit_receipt(seek_call["call_id"], job_id=seek_job["job_id"])
        assert "offer_sha256" not in incomplete_receipt

        # Re-committing with offer/observation after an offer-less commit must be rejected.
        with pytest.raises(FrameworkError) as conflict:
            operations.commit_receipt(
                seek_call["call_id"],
                job_id=seek_job["job_id"],
                offer=json.loads(seek_step["offer_json"]),
                observation=seek_origin["observation"],
                repair_error=seek_origin.get("repair_error"),
            )
        assert conflict.value.code == "operation_receipt_invalid"

        conclude_job = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (conclude_step["decision_job_id"],)))
        conclude_origin = json.loads(conclude_job["payload"])
        conclude_call = db.fetchone("SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'", (conclude_job["job_id"],))
        operations.commit_receipt(
            conclude_call["call_id"],
            job_id=conclude_job["job_id"],
            selection=json.loads(conclude_step["selection_json"]),
            offer=json.loads(conclude_step["offer_json"]),
            observation=conclude_origin["observation"],
            repair_error=conclude_origin.get("repair_error"),
        )

        verify_calls = []
        orig_verify = selection_packet_mod.verify_selected_packet

        def spy_verify(*args, **kwargs):
            verify_calls.append(1)
            return orig_verify(*args, **kwargs)

        monkeypatch.setattr(selection_packet_mod, "verify_selected_packet", spy_verify)
        proof = completion(db.conn, mandate, mode="live", full_verify=False)
        assert proof["completed"]
        # seek_evidence lacked offer_sha256 so it MUST fall back to verify_selected_packet; conclude used fast path.
        assert len(verify_calls) == 1

        # Tampering offer_json summary on the offer_sha256-less step must be caught via fallback.
        db.conn.execute("SAVEPOINT tamper_incomplete")
        changed = json.loads(seek_step["offer_json"])
        changed["summary"] += " tampered"
        db.execute("UPDATE policy_steps SET offer_json=? WHERE step_id=?", (json.dumps(changed), seek_step["step_id"]))
        refused = completion(db.conn, mandate, mode="live", full_verify=False)
        assert not refused["search_completed"] and not refused["completed"]
        db.conn.execute("ROLLBACK TO tamper_incomplete")
        db.conn.execute("RELEASE tamper_incomplete")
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
