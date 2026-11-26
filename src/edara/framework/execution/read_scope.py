"""Bounded memoization for pure reads inside one connection's SQLite snapshot.

Nothing survives the outer read. Writes/rollback/transaction or schema changes
invalidate entries. Dispatch control, owner leases and budget are never cached.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
from inspect import signature
import os
from sys import getsizeof
import threading
from types import MappingProxyType

from .store import digest

_current = ContextVar("scientific_read_scope", default=None)
_LIMIT = 2048
_BYTE_LIMIT = 64 * 1024 * 1024
_ENTRY_LIMIT = 1024 * 1024
_PRIMITIVES = (str, bytes, int, float, bool, type(None))


def freeze_value(value):
    """Recursively wrap containers in read-only views with zero deepcopy."""
    if isinstance(value, _PRIMITIVES) or isinstance(value, (MappingProxyType, frozenset)):
        return value
    if isinstance(value, dict):
        return MappingProxyType({key: freeze_value(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, set):
        return frozenset(freeze_value(item) for item in value)
    return value


def _size(value):
    """Conservative retained size of plain read results, including shared leaves.

    Unknown containers are not cached. Stop counting once the cache's complete
    per-entry allowance is reached; an oversized material must not evict proofs.
    """
    pending, seen, size = [value], set(), 0
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        size += getsizeof(item)
        if size > min(_BYTE_LIMIT, _ENTRY_LIMIT):
            return size
        if isinstance(item, (dict, MappingProxyType)):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
        elif not isinstance(item, _PRIMITIVES):
            return _BYTE_LIMIT + 1
    return size


def _main_db_path(conn) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for item in rows:
            if item[1] == "main":
                return os.path.abspath(item[2]) if item[2] else ""
    except Exception:
        return ""
    return ""


def _file_stamp(db_path: str):
    if not db_path:
        return None
    try:
        st = os.stat(db_path)
        hdr = b""
        if st.st_size >= 28:
            with open(db_path, "rb") as handle:
                handle.seek(24)
                hdr = handle.read(4)
        wal_path = db_path + "-wal"
        wst = os.stat(wal_path) if os.path.exists(wal_path) else None
        return (hdr, st.st_mtime_ns, st.st_size,
                wst.st_mtime_ns if wst else 0, wst.st_size if wst else 0)
    except OSError:
        return None


class StateProjectionCache:
    """Process-scoped bounded LRU returning frozen read-only views (zero deepcopy)."""

    def __init__(self, *, max_entries: int = _LIMIT, max_bytes: int = _BYTE_LIMIT, max_entry_bytes: int = _ENTRY_LIMIT):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_entry_bytes = max_entry_bytes
        self._lock = threading.RLock()
        self._entries: OrderedDict[tuple, tuple[object, int]] = OrderedDict()
        self._bytes = 0
        self._db_epochs: dict[str, int] = {}
        self._conn_changes: OrderedDict[int, tuple[str, int]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._db_epochs.clear()
            self._conn_changes.clear()

    def invalidate(self, db_path: str | None = None) -> None:
        with self._lock:
            if db_path is None:
                self._entries.clear()
                self._bytes = 0
                return
            target = os.path.abspath(db_path)
            self._db_epochs[target] = self._db_epochs.get(target, 0) + 1
            for key in [k for k in self._entries if k[0] == target]:
                _, size = self._entries.pop(key)
                self._bytes -= size

    def _epoch_for(self, conn, db_path: str) -> int:
        if not db_path:
            return 0
        conn_id = id(conn)
        changes = conn.total_changes
        prev = self._conn_changes.get(conn_id)
        if prev is not None and prev[0] == db_path and prev[1] != changes:
            self._db_epochs[db_path] = self._db_epochs.get(db_path, 0) + 1
        self._conn_changes[conn_id] = (db_path, changes)
        self._conn_changes.move_to_end(conn_id)
        while len(self._conn_changes) > 4096:
            self._conn_changes.popitem(last=False)
        return self._db_epochs.get(db_path, 0)

    def snapshot_key(self, conn, func_qualname: str, read_scope_key_value, args_digest: str, *, pinned_file_stamp=None):
        db_path = _main_db_path(conn)
        data_version = conn.execute("PRAGMA data_version").fetchone()[0]
        schema_version = conn.execute("PRAGMA schema_version").fetchone()[0]
        if not db_path:
            db_id = f":memory:{id(conn)}:{conn.total_changes}"
            version_stamp = (data_version, None, 0)
        else:
            db_id = db_path
            epoch = self._epoch_for(conn, db_path)
            fstamp = pinned_file_stamp if pinned_file_stamp is not None else _file_stamp(db_path)
            version_stamp = (data_version, fstamp, epoch)
        return (db_id, version_stamp, schema_version, func_qualname, read_scope_key_value, args_digest)

    def get(self, key: tuple):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.misses += 1
                return None, False
            self._entries.move_to_end(key)
            self.hits += 1
            return entry[0], True

    def put(self, key: tuple, frozen_value) -> None:
        size = _size(frozen_value) + _size(key)
        if size > min(self.max_bytes, self.max_entry_bytes):
            return
        with self._lock:
            if key in self._entries:
                _, old_size = self._entries.pop(key)
                self._bytes -= old_size
            while self._entries and (len(self._entries) >= self.max_entries or self._bytes + size > self.max_bytes):
                _, (_, evicted_size) = self._entries.popitem(last=False)
                self._bytes -= evicted_size
            self._entries[key] = (frozen_value, size)
            self._bytes += size

    def get_or_compute(self, conn, func_qualname: str, read_scope_key_value, args_digest: str,
                       compute, *, pinned_file_stamp=None, allow_cache: bool = True):
        if not allow_cache or conn.in_transaction:
            return freeze_value(compute())
        with self._lock:
            key = self.snapshot_key(conn, func_qualname, read_scope_key_value, args_digest,
                                    pinned_file_stamp=pinned_file_stamp)
            cached, found = self.get(key)
            if found:
                return cached
        changes_before = conn.total_changes
        raw = compute()
        if conn.total_changes != changes_before:
            # Local mutation on this connection must never poison clean snapshots.
            return freeze_value(raw)
        frozen = freeze_value(raw)
        with self._lock:
            db_id = key[0]
            if not db_id.startswith(":memory:"):
                dv_after = conn.execute("PRAGMA data_version").fetchone()[0]
                sv_after = conn.execute("PRAGMA schema_version").fetchone()[0]
                fstamp_after = pinned_file_stamp if pinned_file_stamp is not None else _file_stamp(db_id)
                if (dv_after, fstamp_after, key[1][2]) != key[1] or sv_after != key[2]:
                    return frozen
            self.put(key, frozen)
        return frozen


state_projection_cache = StateProjectionCache()


class _ReadScope:
    def __init__(self, conn, *, enabled):
        self.conn = conn
        self.enabled = enabled
        self.initial_changes = conn.total_changes
        self.values = OrderedDict()
        self.sizes = {}
        self.bytes = 0
        self.stamp = self._stamp() if enabled else None
        self.db_path = _main_db_path(conn) if enabled else ""
        if enabled and self.db_path:
            s1 = _file_stamp(self.db_path)
            dv = self.stamp[2]
            s2 = _file_stamp(self.db_path)
            self.file_stamp = s1 if (s1 == s2 and dv == conn.execute("PRAGMA data_version").fetchone()[0]) else None
        else:
            self.file_stamp = None

    def clear(self):
        self.values.clear()
        self.sizes.clear()
        self.bytes = 0

    def _stamp(self):
        return (self.conn.total_changes, self.conn.in_transaction,
                self.conn.execute("PRAGMA data_version").fetchone()[0],
                self.conn.execute("PRAGMA schema_version").fetchone()[0])

    def read(self, key, compute):
        # A local write disables reuse for this scope without poisoning or
        # discarding clean cross-read snapshots in StateProjectionCache.
        if self.conn.total_changes != self.initial_changes:
            self.clear()
            self.enabled = False
        if not self.enabled:
            return compute()
        before = self._stamp()
        if before != self.stamp:
            self.clear()
            self.stamp = before
        if key in self.values:
            self.values.move_to_end(key)
            cached = self.values[key]
            return cached if isinstance(cached, _PRIMITIVES) else deepcopy(cached)
        value = compute()
        after = self._stamp()
        if after == before:
            size = _size(value) + _size(key)
            if size <= min(_BYTE_LIMIT, _ENTRY_LIMIT):
                # Small scope/identity reads must not repeatedly evict all
                # costly verification results merely by reaching 128 keys.
                while self.values and (len(self.values) >= _LIMIT or self.bytes + size > _BYTE_LIMIT):
                    evicted, _ = self.values.popitem(last=False)
                    self.bytes -= self.sizes.pop(evicted)
                self.values[key] = value if isinstance(value, _PRIMITIVES) else deepcopy(value)
                self.sizes[key] = size
                self.bytes += size
                self.values.move_to_end(key)
        else:
            self.clear()
            self.stamp = after
        return value


@contextmanager
def read_scope(conn, *, stable_transaction=False):
    """Share pure reads; an explicit stable transaction must not end in scope.

    Recovery preflight can opt in while holding its write transaction, before
    any mutation. Arbitrary caller transactions remain uncached by default.
    No budget, ownership or dispatch-control read uses this memoization.
    """
    active = _current.get()
    if active is not None and active.conn is conn:
        yield active
        return
    owns = not conn.in_transaction
    if owns:
        conn.execute("BEGIN")
    # A caller must explicitly guarantee no rollback/rebegin in this scope.
    # Local writes still invalidate and disable memoization immediately.
    token = _current.set(_ReadScope(conn, enabled=owns or stable_transaction))
    try:
        yield _current.get()
    finally:
        _current.reset(token)
        if owns and conn.in_transaction:
            conn.rollback()


def scoped_read(function):
    """Share lower-level reads without caching the whole large observation."""
    @wraps(function)
    def call(first, *args, **kwargs):
        conn = getattr(first, "conn", first)
        with read_scope(conn):
            return function(first, *args, **kwargs)
    return call


def memoized_read(function):
    """Use only on pure record reads, never a publication/dispatch authority."""
    parameters = signature(function)
    receiver = next(iter(parameters.parameters))
    @wraps(function)
    def call(first, *args, **kwargs):
        conn = getattr(first, "conn", first)
        with read_scope(conn) as view:
            from ..policy.research_rounds import read_scope_key
            arguments = parameters.bind(first, *args, **kwargs)
            arguments.apply_defaults()
            del arguments.arguments[receiver]
            # Omitted defaults, explicit defaults and keyword/positional forms
            # describe the same read. They must share its verified result.
            key = (function.__module__, function.__qualname__, read_scope_key(conn), digest(arguments.arguments))
            return view.read(key, lambda: function(first, *args, **kwargs))
    return call


def frozen_read(function):
    """Process-scoped zero-deepcopy read cache returning immutable frozen views."""
    parameters = signature(function)
    receiver = next(iter(parameters.parameters))
    qualname = f"{function.__module__}.{function.__qualname__}"

    @wraps(function)
    def call(first, *args, **kwargs):
        conn = getattr(first, "conn", first)
        from ..policy.research_rounds import read_scope_key
        arguments = parameters.bind(first, *args, **kwargs)
        arguments.apply_defaults()
        del arguments.arguments[receiver]
        scope_key = read_scope_key(conn)
        args_digest = digest(arguments.arguments)
        active = _current.get()
        if conn.in_transaction:
            if active is not None and active.conn is conn:
                local_key = ("frozen_read", function.__module__, function.__qualname__, scope_key, args_digest)
                return freeze_value(active.read(local_key, lambda: function(first, *args, **kwargs)))
            return freeze_value(function(first, *args, **kwargs))
        if active is not None and active.conn is conn:
            allow = active.enabled and conn.total_changes == active.initial_changes
            pinned = active.file_stamp
        else:
            allow = True
            pinned = None
        return state_projection_cache.get_or_compute(
            conn,
            qualname,
            scope_key,
            args_digest,
            lambda: function(first, *args, **kwargs),
            pinned_file_stamp=pinned,
            allow_cache=allow,
        )

    return call
