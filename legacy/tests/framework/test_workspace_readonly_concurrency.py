"""Base readonly workspaces retain SQLite's live-writer coordination."""
from contextlib import ExitStack, closing
import hashlib
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from test_live_execution import install_sender, invoke, live_workspace


@pytest.mark.parametrize("initial_wal", ["missing", "empty"])
def test_readonly_observes_commit_after_initially_missing_or_empty_wal(tmp_path, initial_wal):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 1000)
    database = workspace.root / "application.sqlite"
    wal = database.with_name(database.name + "-wal")
    with ExitStack() as stack:
        writer = None
        if initial_wal == "empty":
            writer = stack.enter_context(closing(workspace.open_connection()))
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            assert wal.is_file() and wal.stat().st_size == 0
        else:
            assert not wal.exists()
        readonly = Workspace(workspace.root, readonly=True)
        reader = stack.enter_context(readonly.connection())
        assert reader.execute("SELECT blocked FROM campaigns").fetchone()[0] == 0
        if writer is None:
            writer = stack.enter_context(closing(workspace.open_connection()))
        writer.execute("UPDATE campaigns SET blocked=1")
        assert wal.stat().st_size > 0
        # This must see the committed WAL, without reopening the connection.
        assert reader.execute("SELECT blocked FROM campaigns").fetchone()[0] == 1
        assert reader.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"


def test_readonly_transaction_keeps_snapshot_and_refreshes_after_rollback(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 1000)
    with closing(workspace.open_connection()) as writer:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        readonly = Workspace(workspace.root, readonly=True)
        with readonly.connection() as reader:
            reader.execute("BEGIN")
            assert tuple(reader.execute("SELECT limit_microusd,blocked FROM campaigns").fetchone()) == (1000, 0)
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE campaigns SET limit_microusd=1200,blocked=1")
            writer.commit()
            assert tuple(reader.execute("SELECT limit_microusd,blocked FROM campaigns").fetchone()) == (1000, 0)
            reader.rollback()
            assert tuple(reader.execute("SELECT limit_microusd,blocked FROM campaigns").fetchone()) == (1200, 1)


def test_readonly_rejects_writes_without_changing_database_or_settled_and_held_costs(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    install_sender(monkeypatch,
        ('{"action":"stop","reason":"Settled offline fixture"}', "stop", 7),
        ('{"action":"stop","reason":"Retained offline response"}', "stop", 9))
    invoke(AsyncCalls(repo), "settled")
    clock.advance()

    def interrupted(boundary, operation):
        if boundary == "after_response_saved":
            raise RuntimeError("retain unsettled fixture")

    with pytest.raises(RuntimeError, match="retain unsettled"):
        invoke(AsyncCalls(repo, fault=interrupted), "unsettled")

    database = repo.workspace.root / "application.sqlite"
    tables = ("campaigns", "scopes", "operations", "operation_scopes", "attempts", "consumption")

    def ledger(db):
        return {table: [tuple(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY rowid")]
            for table in tables}

    with repo.workspace.connection() as writer:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        original = ledger(writer)
        original_sha = hashlib.sha256(database.read_bytes()).hexdigest()
        assert writer.execute("SELECT SUM(cost),SUM(hold) FROM operations").fetchone()[0] > 0
        assert writer.execute("SELECT SUM(hold) FROM operations").fetchone()[0] > 0
        readonly = Workspace(repo.workspace.root, readonly=True)
        with pytest.raises(FrameworkError) as error:
            with readonly.transaction():
                pytest.fail("A readonly workspace entered a write transaction")
        assert error.value.code == "read_only_workspace"
        with readonly.connection() as reader:
            assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
            assert ledger(reader) == original
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.execute("UPDATE operations SET cost=0,hold=0")
            # mode=ro remains a second barrier if a caller disables query_only.
            reader.execute("PRAGMA query_only=OFF")
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.execute("UPDATE operations SET cost=0,hold=0")
        assert ledger(writer) == original
        assert hashlib.sha256(database.read_bytes()).hexdigest() == original_sha
