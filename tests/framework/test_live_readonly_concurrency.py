"""Live inspection uses SQLite locks and snapshots even when the WAL is empty."""
from contextlib import closing
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from edara.framework.version import source_version
from tools import framework_live_attempt as attempt
from tools.framework_live_snapshot import ReadOnlyWorkspace, collect
from test_review_loop import loop_run


def empty_wal_writer(repo):
    writer = repo.workspace.open_connection()
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert attempt._wal_bytes(repo.workspace.root / "application.sqlite") == 0
    return writer


@pytest.mark.parametrize("reader", ["collector", "ledger", "generation"])
def test_empty_wal_does_not_make_live_database_immutable(tmp_path, monkeypatch, reader):
    repo = loop_run(tmp_path)
    original_connect = sqlite3.connect
    opened = []

    def checked_connect(path, *args, **kwargs):
        opened.append(str(path))
        assert kwargs.get("uri") and "mode=ro" in str(path)
        assert "immutable" not in str(path)
        return original_connect(path, *args, **kwargs)

    with closing(empty_wal_writer(repo)):
        monkeypatch.setattr(sqlite3, "connect", checked_connect)
        if reader == "collector":
            workspace = ReadOnlyWorkspace(repo.workspace.root, readonly=True)
            with workspace.connection() as db:
                assert db.execute("PRAGMA query_only").fetchone()[0] == 1
                db.execute("BEGIN")
                assert db.in_transaction
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    db.execute("UPDATE campaigns SET blocked=1")
        elif reader == "ledger":
            snapshot = attempt.read_ledger_snapshot(repo.workspace.root, "proposal", repo.run_id)
            assert snapshot["immutable_read"] is False
        else:
            assert attempt.read_generation_balance(repo.workspace.root, "proposal", 100000)["spent_microusd"] == 0
    assert opened


def test_ledger_snapshot_is_consistent_across_concurrent_commit(tmp_path, monkeypatch):
    repo = loop_run(tmp_path)
    original_connect = sqlite3.connect
    committed = []
    with closing(empty_wal_writer(repo)) as writer:
        class InterleavedRead(sqlite3.Connection):
            def execute(self, statement, *args, **kwargs):
                # The run list has already been read. Commit an atomic state
                # change before the next aggregate query on the same reader.
                if "FROM operations WHERE campaign_id=? AND phase='outcome_unknown'" in statement and not committed:
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (repo.run_id,))
                    writer.execute("UPDATE campaigns SET blocked=1 WHERE campaign_id='proposal'")
                    writer.commit()
                    committed.append(True)
                return super().execute(statement, *args, **kwargs)

        def connect(path, *args, **kwargs):
            return original_connect(path, *args, factory=InterleavedRead, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", connect)
        snapshot = attempt.read_ledger_snapshot(repo.workspace.root, "proposal", repo.run_id)
        assert committed
        assert snapshot["campaign_runs"][0]["stopped"] is False
        assert snapshot["campaign"]["blocked"] == 0
        fresh = attempt.read_ledger_snapshot(repo.workspace.root, "proposal", repo.run_id)
        assert fresh["campaign_runs"][0]["stopped"] is True
        assert fresh["campaign"]["blocked"] == 1


def test_collector_rejects_changed_snapshot_then_verifies_quiescent_state(tmp_path, monkeypatch):
    repo = loop_run(tmp_path)
    readonly = ReadOnlyWorkspace(repo.workspace.root, readonly=True).run(repo.run_id)
    original_observe = readonly.observe
    with closing(empty_wal_writer(repo)) as writer:
        def changing():
            observation = original_observe()
            writer.execute("UPDATE runs SET stop_reason='concurrent inspection fixture' WHERE run_id=?", (repo.run_id,))
            return observation

        monkeypatch.setattr(readonly, "observe", changing)
        assert collect(readonly, source_version()) == {"verified": False, "reason": "snapshot_changed"}
        monkeypatch.setattr(readonly, "observe", original_observe)
        snapshot = collect(readonly, source_version())
        assert snapshot["verified"] is True
        assert snapshot["run"]["stop_reason"] == "concurrent inspection fixture"
        assert collect(readonly, "incorrect-frozen-source") == {
            "verified": False, "reason": "source_version_mismatch"}


def test_backup_does_not_assume_source_stays_immutable_after_empty_wal_check(tmp_path, monkeypatch):
    repo = loop_run(tmp_path)
    source = repo.workspace.root / "application.sqlite"
    target = tmp_path / "backup.sqlite"
    original_connect = sqlite3.connect
    changed = []
    with closing(empty_wal_writer(repo)) as writer:
        def connect(path, *args, **kwargs):
            if str(path).startswith(source.as_uri()) and not changed:
                writer.execute("UPDATE campaigns SET blocked=1 WHERE campaign_id='proposal'")
                changed.append(True)
            return original_connect(path, *args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", connect)
        backup = attempt._backup_database(source, target, wal_bytes=0)
        assert changed and backup["integrity_check"] == "ok"
        with closing(original_connect(target)) as db:
            assert db.execute("SELECT blocked FROM campaigns WHERE campaign_id='proposal'").fetchone()[0] == 1
        assert backup["checkpoint"]["requested_on_real_database"] is False
        assert backup["checkpoint"]["durable_write_performed"] is False
        assert writer.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"


def test_snapshot_launcher_keeps_frozen_interpreter_source_and_collector_binding(tmp_path, monkeypatch):
    python = tmp_path / "environment" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    identity = {"run_id": "frozen-run", "workspace": str(tmp_path / "workspace"), "source_version": "frozen-source"}
    calls = []

    def run(arguments, **kwargs):
        calls.append((arguments, kwargs))
        return SimpleNamespace(stdout=json.dumps({"verified": True, "run_id": identity["run_id"],
            "source_version": identity["source_version"]}))

    monkeypatch.setattr(attempt.subprocess, "run", run)
    result = attempt._read_control_snapshot(tmp_path, identity)
    arguments, kwargs = calls[0]
    collector = attempt.Path(attempt.__file__).with_name("framework_live_snapshot.py")
    assert arguments == [str(python), "-X", "utf8", "-I", "-B", str(collector), "--workspace", identity["workspace"],
        "--run-id", identity["run_id"], "--source-version", identity["source_version"]]
    assert kwargs["check"] is True
    assert result["collector_sha256"] == hashlib.sha256(collector.read_bytes()).hexdigest()


def test_operator_script_loads_adjacent_collector_with_isolated_python():
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-I", "-B", str(attempt.Path(attempt.__file__)), "--help"],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "prepare,start,observe,classify" in result.stdout
