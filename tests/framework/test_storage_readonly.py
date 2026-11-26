"""Unit tests for read-only SQLite primitives, workspace guards, and Database(..., readonly=True)."""
from __future__ import annotations

import errno
import multiprocessing
import os
import sqlite3
import stat
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database
from edara.framework.storage.readonly import (
    _stage_readonly_wal_snapshot,
    is_readonly_workspace,
    open_readonly_sqlite,
    readonly_connection,
)


def _create_sample_db(path: Path, *, wal: bool = False) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.execute("INSERT INTO items(id, name) VALUES (1, 'alpha')")
        conn.commit()
    finally:
        conn.close()
    if wal:
        # Checkpoint and remove sidecar files so we can verify readonly opens create zero -wal/-shm.
        c2 = sqlite3.connect(str(path))
        try:
            c2.execute("PRAGMA journal_mode=DELETE")
            c2.commit()
        finally:
            c2.close()
    return path


def test_open_readonly_sqlite_enforces_query_only_and_row_factory(tmp_path):
    db_path = _create_sample_db(tmp_path / "sample.db")
    conn = open_readonly_sqlite(db_path)
    try:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        row = conn.execute("SELECT id, name FROM items WHERE id=1").fetchone()
        assert isinstance(row, sqlite3.Row)
        assert row["name"] == "alpha"
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO items(id, name) VALUES (2, 'beta')")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE extra (x INTEGER)")
    finally:
        conn.close()


def test_open_readonly_sqlite_immutable_creates_no_wal_or_shm(tmp_path):
    ws = tmp_path / "ro_ws"
    ws.mkdir()
    db_path = _create_sample_db(ws / "research.db")
    os.chmod(db_path, 0o444)
    os.chmod(ws, 0o555)
    try:
        with readonly_connection(db_path, immutable=True) as conn:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT name FROM items").fetchone()["name"] == "alpha"
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("UPDATE items SET name='forged' WHERE id=1")
        assert not (ws / "research.db-wal").exists()
        assert not (ws / "research.db-shm").exists()
    finally:
        os.chmod(ws, 0o755)
        os.chmod(db_path, 0o644)


def test_is_readonly_workspace_detects_markers_and_permissions(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert is_readonly_workspace(ws) is False

    marker = ws / ".readonly"
    marker.write_text("", encoding="utf-8")
    assert is_readonly_workspace(ws) is True
    marker.unlink()
    assert is_readonly_workspace(ws) is False

    deliveries = ws / "deliveries"
    deliveries.mkdir()
    os.chmod(deliveries, 0o555)
    try:
        assert is_readonly_workspace(ws) is True
    finally:
        os.chmod(deliveries, 0o755)
    assert is_readonly_workspace(ws) is False

    os.chmod(ws, 0o555)
    try:
        assert is_readonly_workspace(ws) is True
    finally:
        os.chmod(ws, 0o755)


def test_database_readonly_blocks_initialize_and_mutations_with_zero_sidecars(tmp_path):
    db_path = tmp_path / "db_dir" / "research.db"
    rw_db = Database(db_path)
    rw_db.meta_set("k", "v")
    rw_db.close()

    # Switch back to DELETE journal mode and remove any -wal/-shm before readonly open.
    c = sqlite3.connect(str(db_path))
    try:
        c.execute("PRAGMA journal_mode=DELETE")
        c.commit()
    finally:
        c.close()
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.exists():
            sidecar.unlink()

    with pytest.raises(FrameworkError) as init_err:
        Database(db_path, initialize=True, readonly=True)
    assert init_err.value.code == "readonly_database_init"

    missing_parent = tmp_path / "never_created" / "research.db"
    with pytest.raises(sqlite3.OperationalError):
        Database(missing_parent, initialize=False, readonly=True)
    assert not missing_parent.parent.exists()

    ro_db = Database(db_path, initialize=False, readonly=True)
    try:
        assert ro_db.meta_get("k") == "v"
        assert ro_db.execute("PRAGMA query_only").fetchone()[0] == 1
        assert not db_path.with_name(db_path.name + "-wal").exists()
        assert not db_path.with_name(db_path.name + "-shm").exists()

        with pytest.raises(FrameworkError) as tx_err:
            with ro_db.transaction():
                pass
        assert tx_err.value.code == "readonly_database"

        with pytest.raises(FrameworkError) as meta_err:
            ro_db.meta_set("k", "mutated")
        assert meta_err.value.code == "readonly_database"

        with pytest.raises(FrameworkError) as ev_err:
            ro_db.event("p1", "test_event")
        assert ev_err.value.code == "readonly_database"

        with pytest.raises(sqlite3.OperationalError):
            ro_db.execute("INSERT INTO meta(key, value) VALUES('x', 'y')")
    finally:
        ro_db.close()


def _create_wal_db(ws: Path, *, truncate_clean: bool = False) -> Path:
    db_path = ws / "research.db"
    db = Database(db_path)
    try:
        db.meta_set("k", "from_db")
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        db.close()
    if truncate_clean:
        # Cleanly close so -wal/-shm are removed while preserving WAL journal mode in DB header.
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
    return db_path


def test_wal_cleanly_closed_in_readonly_dir_creates_no_sidecars_or_mtime_change(tmp_path):
    ws = tmp_path / "wal_clean_ro"
    ws.mkdir()
    db_path = _create_wal_db(ws, truncate_clean=True)
    assert not (ws / "research.db-wal").exists()
    assert not (ws / "research.db-shm").exists()

    os.chmod(db_path, 0o444)
    os.chmod(ws, 0o555)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_db_stat = (db_path.stat().st_size, db_path.stat().st_mtime_ns)

        with readonly_connection(db_path) as conn:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT value FROM meta WHERE key='k'").fetchone()["value"] == "from_db"

        ro_db = Database(db_path, initialize=False, readonly=True)
        try:
            assert ro_db.meta_get("k") == "from_db"
            assert ro_db.execute("PRAGMA query_only").fetchone()[0] == 1
        finally:
            ro_db.close()

        assert not (ws / "research.db-wal").exists()
        assert not (ws / "research.db-shm").exists()
        assert ws.stat().st_mtime_ns == before_dir_mtime
        assert (db_path.stat().st_size, db_path.stat().st_mtime_ns) == before_db_stat
    finally:
        os.chmod(ws, 0o755)
        os.chmod(db_path, 0o644)


def test_wal_zero_byte_sidecars_in_readonly_dir_preserve_mtimes(tmp_path):
    ws = tmp_path / "wal_zero_ro"
    ws.mkdir()
    db_path = _create_wal_db(ws, truncate_clean=True)
    wal_path = ws / "research.db-wal"
    shm_path = ws / "research.db-shm"
    # Simulate historical WAL DB with 0-byte -wal and existing -shm (like v22/v24).
    c = sqlite3.connect(str(db_path))
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        c.close()
    if not wal_path.exists():
        wal_path.write_bytes(b"")
    if not shm_path.exists():
        shm_path.write_bytes(b"\x00" * 32768)
    assert wal_path.stat().st_size == 0

    for p in (db_path, wal_path, shm_path):
        os.chmod(p, 0o444)
    os.chmod(ws, 0o555)
    try:
        before_dir_mtime = ws.stat().st_mtime_ns
        before_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in (db_path, wal_path, shm_path)
        }

        with readonly_connection(db_path) as conn:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT value FROM meta WHERE key='k'").fetchone()["value"] == "from_db"

        ro_db = Database(db_path, initialize=False, readonly=True)
        try:
            assert ro_db.meta_get("k") == "from_db"
        finally:
            ro_db.close()

        assert ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in (db_path, wal_path, shm_path)
        }
        assert after_stats == before_stats
    finally:
        os.chmod(ws, 0o755)
        for p in (db_path, wal_path, shm_path):
            if p.exists():
                os.chmod(p, 0o644)


def test_wal_nonempty_in_readonly_dir_reads_wal_frames_without_source_mutation(tmp_path):
    ws = tmp_path / "wal_active_ro"
    ws.mkdir()
    db_path = _create_wal_db(ws, truncate_clean=True)

    # Keep writer open while copying active WAL/SHM to simulate uncheckpointed WAL (like v25).
    writer = Database(db_path, initialize=False)
    try:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.meta_set("wal_only", "from_wal_frame")
        wal_src = ws / "research.db-wal"
        shm_src = ws / "research.db-shm"
        assert wal_src.exists() and wal_src.stat().st_size > 0

        ro_ws = tmp_path / "wal_active_ro_frozen"
        ro_ws.mkdir()
        for src in (db_path, wal_src, shm_src):
            if src.exists():
                (ro_ws / src.name).write_bytes(src.read_bytes())
    finally:
        writer.close()

    ro_db_path = ro_ws / "research.db"
    ro_wal = ro_ws / "research.db-wal"
    ro_shm = ro_ws / "research.db-shm"
    for p in (ro_db_path, ro_wal, ro_shm):
        if p.exists():
            os.chmod(p, 0o444)
    os.chmod(ro_ws, 0o555)
    try:
        before_dir_mtime = ro_ws.stat().st_mtime_ns
        before_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(ro_ws.iterdir())
        }

        with readonly_connection(ro_db_path) as conn:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT value FROM meta WHERE key='k'").fetchone()["value"] == "from_db"
            assert conn.execute("SELECT value FROM meta WHERE key='wal_only'").fetchone()["value"] == "from_wal_frame"
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("INSERT INTO meta(key, value) VALUES('forged', 'no')")

        ro_db = Database(ro_db_path, initialize=False, readonly=True)
        try:
            assert ro_db.meta_get("wal_only") == "from_wal_frame"
        finally:
            ro_db.close()

        assert ro_ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {
            p.name: (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(ro_ws.iterdir())
        }
        assert after_stats == before_stats
    finally:
        os.chmod(ro_ws, 0o755)
        for p in (ro_db_path, ro_wal, ro_shm):
            if p.exists():
                os.chmod(p, 0o644)


def test_open_readonly_sqlite_escapes_special_uri_chars_and_respects_live_wal(tmp_path):
    special_dir = tmp_path / "dir #1?%20space"
    special_dir.mkdir()
    db_path = _create_wal_db(special_dir, truncate_clean=True)
    special_db = special_dir / "res#ea?rch%20.db"
    db_path.rename(special_db)

    with readonly_connection(special_db) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='k'").fetchone()["value"] == "from_db"

    # Explicit immutable=False on a writable path observes subsequent WAL commits from another connection.
    ro_conn = open_readonly_sqlite(special_db, immutable=False)
    rw_conn = Database(special_db, initialize=False)
    try:
        rw_conn.meta_set("live_wal", "visible")
        assert ro_conn.execute("SELECT value FROM meta WHERE key='live_wal'").fetchone()["value"] == "visible"
    finally:
        rw_conn.close()
        ro_conn.close()


def _concurrent_wal_reader_worker(db_path_str: str, barrier, queue) -> None:
    try:
        barrier.wait(timeout=15.0)
        with readonly_connection(db_path_str) as conn:
            qonly = conn.execute("PRAGMA query_only").fetchone()[0]
            val = conn.execute("SELECT value FROM meta WHERE key='wal_only'").fetchone()["value"]
        queue.put(("ok", val, qonly))
    except BaseException as exc:
        queue.put(("err", f"{type(exc).__name__}: {exc}", None))


def _create_frozen_nonempty_wal_ws(tmp_path: Path, name: str) -> tuple[Path, Path]:
    ws = tmp_path / f"{name}_seed"
    ws.mkdir()
    db_path = _create_wal_db(ws, truncate_clean=True)
    writer = Database(db_path, initialize=False)
    try:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.meta_set("wal_only", "from_wal_frame")
        wal_src = ws / "research.db-wal"
        shm_src = ws / "research.db-shm"
        assert wal_src.exists() and wal_src.stat().st_size > 0
        ro_ws = tmp_path / name
        ro_ws.mkdir()
        for src in (db_path, wal_src, shm_src):
            if src.exists():
                (ro_ws / src.name).write_bytes(src.read_bytes())
    finally:
        writer.close()
    for p in sorted(ro_ws.iterdir()):
        os.chmod(p, 0o444)
    os.chmod(ro_ws, 0o555)
    return ro_ws, ro_ws / "research.db"


def _unfreeze_ws(ro_ws: Path) -> None:
    if ro_ws.exists():
        os.chmod(ro_ws, 0o755)
        for p in ro_ws.iterdir():
            os.chmod(p, 0o644)


def test_wal_nonempty_concurrent_multiprocess_barrier_staging(tmp_path, monkeypatch):
    ro_tmp = tmp_path / "ro_tmp"
    ro_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(ro_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(ro_tmp))

    ro_ws, ro_db_path = _create_frozen_nonempty_wal_ws(tmp_path, "wal_mp_ro")
    try:
        before_dir_mtime = ro_ws.stat().st_mtime_ns
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ro_ws.iterdir())}

        n_procs = 8
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(n_procs)
        queue = ctx.Queue()
        procs = [
            ctx.Process(target=_concurrent_wal_reader_worker, args=(str(ro_db_path), barrier, queue))
            for _ in range(n_procs)
        ]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=20)
            assert proc.exitcode == 0

        results = [queue.get(timeout=5) for _ in range(n_procs)]
        assert results == [("ok", "from_wal_frame", 1)] * n_procs

        snap_root = ro_tmp / "edara-ro-snapshots"
        assert snap_root.is_dir()
        assert stat.S_IMODE(snap_root.stat().st_mode) == 0o700
        dirs = [p for p in snap_root.iterdir() if p.is_dir()]
        assert len(dirs) == 1
        assert not any(p.name.startswith(".tmp-") for p in dirs)
        assert (dirs[0] / ".ready").is_file()
        assert (dirs[0] / "research.db").is_file()
        lock_files = [p for p in snap_root.iterdir() if p.is_file() and p.name.endswith(".lock")]
        assert len(lock_files) == 1
        assert stat.S_IMODE(lock_files[0].stat().st_mode) == 0o600

        assert ro_ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ro_ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_ws(ro_ws)


def test_wal_nonempty_concurrent_threads_barrier_staging(tmp_path, monkeypatch):
    ro_tmp = tmp_path / "ro_tmp"
    ro_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(ro_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(ro_tmp))

    ro_ws, ro_db_path = _create_frozen_nonempty_wal_ws(tmp_path, "wal_mt_ro")
    try:
        before_dir_mtime = ro_ws.stat().st_mtime_ns
        before_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ro_ws.iterdir())}

        n_threads = 8
        barrier = threading.Barrier(n_threads)

        def read_once() -> tuple[str, int]:
            barrier.wait(timeout=15.0)
            with readonly_connection(ro_db_path) as conn:
                qonly = conn.execute("PRAGMA query_only").fetchone()[0]
                val = conn.execute("SELECT value FROM meta WHERE key='wal_only'").fetchone()["value"]
            return val, qonly

        with ThreadPoolExecutor(max_workers=n_threads) as pool:
            futures = [pool.submit(read_once) for _ in range(n_threads)]
            results = [fut.result(timeout=20) for fut in futures]
        assert results == [("from_wal_frame", 1)] * n_threads

        assert ro_ws.stat().st_mtime_ns == before_dir_mtime
        after_stats = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(ro_ws.iterdir())}
        assert after_stats == before_stats
    finally:
        _unfreeze_ws(ro_ws)


def test_stage_readonly_wal_snapshot_oserror_race_fallback(tmp_path, monkeypatch):
    import shutil

    ro_tmp = tmp_path / "ro_tmp"
    ro_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(ro_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(ro_tmp))

    ro_ws, ro_db_path = _create_frozen_nonempty_wal_ws(tmp_path, "wal_race_ro")
    try:
        resolved_db = ro_db_path.resolve()
        wal_path = resolved_db.with_name("research.db-wal")
        orig_rename = Path.rename

        def race_rename_with_ready(self: Path, target: Path):
            if self.name.startswith(".tmp-"):
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self / "research.db", target / "research.db")
                shutil.copy2(self / ".ready", target / ".ready")
                raise OSError(errno.ENOTEMPTY, "Directory not empty")
            return orig_rename(self, target)

        monkeypatch.setattr(Path, "rename", race_rename_with_ready)
        snap_db = _stage_readonly_wal_snapshot(resolved_db, wal_path)
        assert snap_db.is_file()
        assert snap_db.parent.name != ""
        snap_root = ro_tmp / "edara-ro-snapshots"
        assert not any(p.name.startswith(".tmp-") for p in snap_root.iterdir())

        # Remove complete snapshot dir and simulate OSError WITHOUT .ready -> must re-raise.
        shutil.rmtree(snap_db.parent)

        def race_rename_without_ready(self: Path, target: Path):
            if self.name.startswith(".tmp-"):
                raise OSError(errno.ENOTEMPTY, "Directory not empty")
            return orig_rename(self, target)

        monkeypatch.setattr(Path, "rename", race_rename_without_ready)
        with pytest.raises(OSError):
            _stage_readonly_wal_snapshot(resolved_db, wal_path)
        assert not any(p.name.startswith(".tmp-") for p in snap_root.iterdir())
    finally:
        _unfreeze_ws(ro_ws)
