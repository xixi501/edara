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
from sys import getsizeof

from .store import digest

_current = ContextVar("scientific_read_scope", default=None)
_LIMIT = 2048
_BYTE_LIMIT = 64 * 1024 * 1024
_ENTRY_LIMIT = 1024 * 1024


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
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
        elif not isinstance(item, (str, bytes, int, float, bool, type(None))):
            return _BYTE_LIMIT + 1
    return size


class _ReadScope:
    def __init__(self, conn, *, enabled):
        self.conn = conn
        self.enabled = enabled
        self.initial_changes = conn.total_changes
        self.values = OrderedDict()
        self.sizes = {}
        self.bytes = 0
        self.stamp = self._stamp() if enabled else None

    def clear(self):
        self.values.clear()
        self.sizes.clear()
        self.bytes = 0

    def _stamp(self):
        return (self.conn.total_changes, self.conn.in_transaction,
                self.conn.execute("PRAGMA data_version").fetchone()[0],
                self.conn.execute("PRAGMA schema_version").fetchone()[0])

    def read(self, key, compute):
        # A write/rollback cycle can restore in_transaction without changing
        # data_version. Never cache again after a local write in this scope.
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
            return deepcopy(self.values[key])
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
                self.values[key] = deepcopy(value)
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
