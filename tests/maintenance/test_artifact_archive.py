from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import zipfile
import pytest
from tools.artifact_archive import CleanupError, prepare_archive, restore_archive, restore_original_locations, verify_archive
from tools import test_runner
from tools import artifact_archive as archive_tool

def sources(tmp_path):
    root = tmp_path / "sources"
    for name in ("failed-run", "later-run"):
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "empty").mkdir()
        (directory / "original.pdf").write_bytes(b"%PDF-1.4\nidentical original bytes")
        (directory / "verdict.json").write_text(json.dumps({"verdict": "rejected", "run": name}), encoding="utf-8")
    return root


def test_archive_deduplicates_bytes_and_restores_entire_selected_tree(tmp_path):
    root = sources(tmp_path)
    entries = sorted(root.iterdir())
    report = prepare_archive(root, entries, tmp_path / "archive")
    assert report["unique_object_count"] == 3
    assert report["file_count"] == 4
    assert report["deleted"] == 0
    assert all((entry / "original.pdf").exists() for entry in entries)
    identifier = report["index"]["entries"][0]["entry_id"]
    receipt = restore_archive(tmp_path / "archive/artifacts.zip", tmp_path / "restored",
        expected_sha256=report["archive_sha256"], entry_ids=[identifier])
    assert receipt["file_closure_verified"]
    assert (tmp_path / "restored" / identifier / "empty").is_dir()
    assert json.loads((tmp_path / "restored" / identifier / "verdict.json").read_text())["verdict"] == "rejected"
    assert not (tmp_path / "restored" / report["index"]["entries"][1]["entry_id"]).exists()


def test_archive_refuses_protected_incomplete_or_overlapping_trees(tmp_path):
    root = sources(tmp_path)
    entries = sorted(root.iterdir())
    (entries[0] / ".git").mkdir()
    with pytest.raises(CleanupError, match="protected"):
        prepare_archive(root, entries, tmp_path / "archive")
    assert not (tmp_path / "archive").exists()
    with pytest.raises(CleanupError, match="external"):
        prepare_archive(root, entries, root / "archive")
    with pytest.raises(CleanupError, match="direct children"):
        prepare_archive(root, [tmp_path], tmp_path / "another")


def test_archive_detects_modified_archive_and_restoration_does_not_overwrite(tmp_path):
    root = sources(tmp_path)
    report = prepare_archive(root, sorted(root.iterdir()), tmp_path / "archive")
    path = tmp_path / "archive/artifacts.zip"
    with pytest.raises(CleanupError, match="hash"):
        verify_archive(path, expected_sha256="0" * 64)
    with pytest.raises(CleanupError, match="new directory"):
        restore_archive(path, root, expected_sha256=report["archive_sha256"],
                        entry_ids=[report["index"]["entries"][0]["entry_id"]])
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("unexpected.json", b"{}")
    with pytest.raises(CleanupError, match="closure"):
        verify_archive(path)


def test_original_location_restore_preserves_embedded_paths_and_never_overwrites(tmp_path):
    root = sources(tmp_path)
    original = root / "failed-run"
    (original / "original-path.json").write_text(json.dumps({"path": str(original), "status": "failed"}), encoding="utf-8")
    report = prepare_archive(root, [original], tmp_path / "archive")
    archive = tmp_path / "archive/artifacts.zip"
    identifier = report["index"]["entries"][0]["entry_id"]
    with pytest.raises(CleanupError, match="absent"):
        restore_original_locations(archive, root, tmp_path / "refused.json",
            expected_sha256=report["archive_sha256"], entry_ids=[identifier])
    # This is newly-created test input, not a historical user run.
    assert original.resolve().is_relative_to(tmp_path.resolve())
    shutil.rmtree(original)
    restored = restore_original_locations(archive, root, tmp_path / "restored.json",
        expected_sha256=report["archive_sha256"], entry_ids=[identifier])
    assert restored["results"][0]["status"] == "restored"
    assert json.loads((original / "original-path.json").read_text()) == {"path": str(original), "status": "failed"}
    assert (root / "later-run").is_dir()


def test_scratch_cleanup_failure_does_not_relabel_completed_restoration(tmp_path, monkeypatch):
    root = sources(tmp_path)
    original = root / "failed-run"
    report = prepare_archive(root, [original], tmp_path / "archive")
    assert original.resolve().is_relative_to(tmp_path.resolve())
    shutil.rmtree(original)

    def cleanup_failed(session):
        raise OSError("scratch cleanup interrupted")

    monkeypatch.setattr(test_runner, "cleanup_successful_session", cleanup_failed)
    receipt = tmp_path / "restored.json"
    with pytest.raises(OSError, match="cleanup interrupted"):
        restore_original_locations(tmp_path / "archive/artifacts.zip", root, receipt,
            expected_sha256=report["archive_sha256"], entry_ids=[report["index"]["entries"][0]["entry_id"]])
    outcome = json.loads(receipt.read_bytes())["results"][0]
    assert outcome["status"] == "restored_cleanup_failed"
    assert outcome["file_closure_verified"] is True
    assert json.loads((original / "verdict.json").read_bytes())["verdict"] == "rejected"


def reviewed_archive(tmp_path):
    root = sources(tmp_path)
    report = prepare_archive(root, sorted(root.iterdir()), tmp_path / "archive")
    suite = {"file_closure_verdict": "passed", "archive_sha256": report["archive_sha256"]}
    suite_bytes = archive_tool.canonical_bytes(suite)
    (tmp_path / "archive/restore-suite.json").write_bytes(suite_bytes)
    rows, restored = [], []
    for entry in report["index"]["entries"]:
        restore_archive(tmp_path / "archive/artifacts.zip", tmp_path / ("restored-" + entry["entry_id"]),
            expected_sha256=report["archive_sha256"], entry_ids=[entry["entry_id"]])
        rows.append({"entry_id": entry["entry_id"], "absolute_path": entry["source_path"],
            "archive_path": str(tmp_path / "archive/artifacts.zip"), "archive_sha256": report["archive_sha256"],
            "tree_sha256": entry["scan"]["tree_sha256"], "logical_bytes": entry["scan"]["logical_bytes"],
            "restore_file_closure_verified": True})
        restored.append({"entry_id": entry["entry_id"], "verdict": "passed", "file_closure_verified": True,
            "source_tree_sha256": entry["scan"]["tree_sha256"], "source_path": entry["source_path"]})
    (tmp_path / "archive/restore-verification.jsonl").write_bytes(
        b"".join((json.dumps(row) + "\n").encode() for row in restored))
    review = {"schema_version": "edara.local-archived-artifact-review/v1", "source_root": str(root),
        "entries": rows, "archive_sha256": report["archive_sha256"],
        "restore_suite_sha256": hashlib.sha256(suite_bytes).hexdigest()}
    path = tmp_path / "archive/review.json"
    path.write_bytes(archive_tool.canonical_bytes(review))
    return path, hashlib.sha256(path.read_bytes()).hexdigest(), rows


@pytest.mark.skipif(os.name != "nt", reason="Windows retained-archive protection")
def test_archived_copy_disposal_keeps_archive_and_unapproved_sources(tmp_path, monkeypatch):
    review, sha, rows = reviewed_archive(tmp_path)
    monkeypatch.setattr(archive_tool, "_active_source_references", lambda paths: [])
    result = archive_tool.delete_archived_copies(review, review_sha256=sha,
        approved_ids=[rows[0]["entry_id"]], inactive_confirmed=True, receipt_path=tmp_path / "deleted.json")
    assert result["results"][0]["status"] == "deleted"
    assert result["retained_archive_verified"] is True
    assert not Path(rows[0]["absolute_path"]).exists()
    assert Path(rows[1]["absolute_path"]).exists()
    # The verified retained archive restores the exact originally rejected bytes.
    restore_original_locations(tmp_path / "archive/artifacts.zip", tmp_path / "sources", tmp_path / "rollback.json",
        expected_sha256=rows[0]["archive_sha256"], entry_ids=[rows[0]["entry_id"]])
    assert json.loads((Path(rows[0]["absolute_path"]) / "verdict.json").read_bytes())["verdict"] == "rejected"


@pytest.mark.skipif(os.name != "nt", reason="Windows retained-archive protection")
@pytest.mark.parametrize("change", ["source", "review", "activity", "restore", "confirmation", "receipt_inside"])
def test_archived_copy_disposal_preflights_entire_batch_before_deletion(tmp_path, monkeypatch, change):
    review, sha, rows = reviewed_archive(tmp_path)
    monkeypatch.setattr(archive_tool, "_active_source_references", lambda paths: [] if change != "activity" else [{"pid": 123}])
    receipt = tmp_path / "deleted.json"
    if change == "source":
        (Path(rows[1]["absolute_path"]) / "late-result.txt").write_text("preserve")
    elif change == "review":
        sha = "0" * 64
    elif change == "restore":
        (tmp_path / "archive/restore-suite.json").write_bytes(b"{}")
    elif change == "receipt_inside":
        receipt = Path(rows[0]["absolute_path"]) / "receipt.json"
    with pytest.raises((CleanupError, KeyError)):
        archive_tool.delete_archived_copies(review, review_sha256=sha,
            approved_ids=[row["entry_id"] for row in rows], inactive_confirmed=change != "confirmation", receipt_path=receipt)
    assert all(Path(row["absolute_path"]).is_dir() for row in rows)
    assert not receipt.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows retained-archive protection")
def test_retained_archive_cannot_be_written_or_removed_during_disposal(tmp_path):
    path = tmp_path / "archive.zip"
    path.write_bytes(b"retained bytes")
    with archive_tool._protected_archive(path):
        assert path.read_bytes() == b"retained bytes"
        with pytest.raises(OSError):
            path.write_bytes(b"corruption")
        with pytest.raises(OSError):
            path.unlink()
    assert path.read_bytes() == b"retained bytes"
