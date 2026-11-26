"""Read-only SQLite connection helpers and workspace writability guards."""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:
    fcntl = None

_SNAPSHOT_LOCK = threading.Lock()


def _snapshot_cache_root() -> Path:
    return Path(tempfile.gettempdir()) / "edara-ro-snapshots"


def _ensure_snapshot_root(root: Path) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        st = root.stat()
        if (
            stat.S_IMODE(st.st_mode) != 0o700
            and (not hasattr(os, "geteuid") or st.st_uid == os.geteuid())
        ):
            os.chmod(root, 0o700)
    except OSError:
        pass


def _stage_readonly_wal_snapshot(
    resolved_db: Path,
    wal_path: Path | None,
    shm_path: Path | None = None,
) -> Path:
    """Stage an immutable temp snapshot of (db, db-wal, db-shm) without touching source mtimes."""
    if shm_path is None:
        candidate = resolved_db.with_name(resolved_db.name + "-shm")
        if not candidate.exists() and wal_path is not None:
            candidate = wal_path.with_name(resolved_db.name + "-shm")
        shm_path = candidate
    db_st = resolved_db.stat()
    wal_st = wal_path.stat() if wal_path is not None and wal_path.exists() else None
    shm_st = shm_path.stat() if shm_path is not None and shm_path.exists() else None
    key_basis = "|".join(
        [
            str(resolved_db),
            str(db_st.st_ino),
            str(db_st.st_size),
            str(db_st.st_mtime_ns),
            str(wal_st.st_ino) if wal_st else "0",
            str(wal_st.st_size) if wal_st else "0",
            str(wal_st.st_mtime_ns) if wal_st else "0",
            str(shm_st.st_ino) if shm_st else "0",
            str(shm_st.st_size) if shm_st else "0",
            str(shm_st.st_mtime_ns) if shm_st else "0",
        ]
    )
    key = hashlib.sha256(key_basis.encode("utf-8")).hexdigest()[:24]
    root = _snapshot_cache_root()
    snap_dir = root / key
    snap_db = snap_dir / resolved_db.name
    ready_marker = snap_dir / ".ready"
    if ready_marker.is_file() and snap_db.is_file():
        return snap_db
    with _SNAPSHOT_LOCK:
        if ready_marker.is_file() and snap_db.is_file():
            return snap_db
        _ensure_snapshot_root(root)
        lock_path = root / f".{key}.lock"
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                if ready_marker.is_file() and snap_db.is_file():
                    return snap_db
                if snap_dir.exists():
                    shutil.rmtree(snap_dir, ignore_errors=True)
                stage_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{key}-", dir=str(root)))
                try:
                    shutil.copy2(resolved_db, stage_dir / resolved_db.name)
                    os.chmod(stage_dir / resolved_db.name, 0o644)
                    if wal_path is not None and wal_path.exists():
                        shutil.copy2(wal_path, stage_dir / f"{resolved_db.name}-wal")
                        os.chmod(stage_dir / f"{resolved_db.name}-wal", 0o644)
                    if shm_path is not None and shm_path.exists():
                        shutil.copy2(shm_path, stage_dir / f"{resolved_db.name}-shm")
                        os.chmod(stage_dir / f"{resolved_db.name}-shm", 0o644)
                    (stage_dir / ".ready").write_text(key_basis, encoding="utf-8")
                    try:
                        stage_dir.rename(snap_dir)
                    except OSError:
                        shutil.rmtree(stage_dir, ignore_errors=True)
                        if ready_marker.is_file() and snap_db.is_file():
                            return snap_db
                        raise
                except Exception:
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    raise
                return snap_db
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def open_readonly_sqlite(
    path: str | Path,
    *,
    timeout: float = 5.0,
    immutable: bool | None = None,
    check_same_thread: bool = True,
    readonly_static: bool = False,
) -> sqlite3.Connection:
    """Open an existing SQLite database strictly read-only with PRAGMA query_only=ON."""
    raw_path = Path(path)
    resolved = raw_path.resolve()
    target = resolved
    def _resolve_wal_and_shm() -> tuple[Path, Path]:
        wal = resolved.with_name(resolved.name + "-wal")
        if not wal.exists():
            raw_wal = raw_path.with_name(raw_path.name + "-wal")
            if raw_wal.exists():
                wal = raw_wal
        shm = resolved.with_name(resolved.name + "-shm")
        if not shm.exists():
            raw_shm = raw_path.with_name(raw_path.name + "-shm")
            if raw_shm.exists():
                shm = raw_shm
        return wal, shm

    if immutable is True:
        use_immutable = True
    elif immutable is False:
        use_immutable = False
        if readonly_static and resolved.is_file():
            wal_path, shm_path = _resolve_wal_and_shm()
            if wal_path.exists() or shm_path.exists():
                target = _stage_readonly_wal_snapshot(
                    resolved,
                    wal_path if wal_path.exists() else None,
                    shm_path if shm_path.exists() else None,
                )
    else:
        ro_protected = bool(
            readonly_static
            or _path_is_readonly(raw_path)
            or _path_is_readonly(resolved)
            or is_readonly_workspace(raw_path.parent)
            or is_readonly_workspace(resolved.parent)
        )
        if ro_protected and resolved.is_file():
            wal_path, shm_path = _resolve_wal_and_shm()
            if not wal_path.exists() or wal_path.stat().st_size == 0:
                use_immutable = True
            else:
                target = _stage_readonly_wal_snapshot(
                    resolved,
                    wal_path,
                    shm_path if shm_path.exists() else None,
                )
                use_immutable = False
        else:
            use_immutable = False

    uri = f"{target.as_uri()}?mode=ro"
    if use_immutable:
        uri += "&immutable=1"
    conn = sqlite3.connect(
        uri,
        uri=True,
        timeout=timeout,
        check_same_thread=check_same_thread,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def readonly_connection(
    path: str | Path,
    *,
    timeout: float = 5.0,
    immutable: bool | None = None,
    check_same_thread: bool = True,
    readonly_static: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Context manager yielding a strictly read-only SQLite connection."""
    with closing(
        open_readonly_sqlite(
            path,
            timeout=timeout,
            immutable=immutable,
            check_same_thread=check_same_thread,
            readonly_static=readonly_static,
        )
    ) as conn:
        yield conn


def _path_is_readonly(target: Path) -> bool:
    """Detect read-only filesystem mount, lack of write mode bits, or non-root W_OK denial."""
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if not probe.exists():
        return False
    try:
        if hasattr(os, "statvfs") and hasattr(os, "ST_RDONLY"):
            if os.statvfs(probe).f_flag & os.ST_RDONLY:
                return True
        st = probe.stat()
        mode = stat.S_IMODE(st.st_mode)
        if (mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)) == 0:
            return True
        if hasattr(os, "geteuid") and os.geteuid() != 0 and not os.access(probe, os.W_OK):
            return True
    except OSError:
        return True
    return False


def is_readonly_workspace(path: str | Path) -> bool:
    """Return True if the workspace is explicitly marked read-only or is non-writable."""
    ws = Path(path)
    if ws.exists():
        if (ws / ".readonly").exists() or (ws / ".edara-readonly").exists():
            return True
        if _path_is_readonly(ws):
            return True
        deliveries = ws / "deliveries"
        if deliveries.exists() and _path_is_readonly(deliveries):
            return True
        db_file = ws / "research.db"
        if db_file.is_file() and _path_is_readonly(db_file):
            return True
        return False
    return _path_is_readonly(ws)
