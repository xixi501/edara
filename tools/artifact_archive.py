"""Verified local archives, restoration, and separately approved copy disposal."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edara.path_utils import filesystem_path
from tools.artifact_cleanup import CleanupError, _absolute, _reject_links, canonical_bytes, scan_tree
from tools import test_runner

SCHEMA = "edara.local-artifact-archive/v1"


def _relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value or ":" in value:
        raise CleanupError("Archive relative path is invalid.")
    return path


def verify_archive(path: Path, *, expected_sha256: str | None = None) -> dict[str, object]:
    path = _absolute(path)
    _reject_links(path)
    archive_hash = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            archive_hash.update(block)
    if expected_sha256 is not None and archive_hash.hexdigest() != expected_sha256:
        raise CleanupError("Archive differs from the reviewed content hash.")
    with zipfile.ZipFile(filesystem_path(path)) as archive:
        raw = archive.read("index.json")
        index = json.loads(raw)
        if (not isinstance(index, dict) or set(index) != {"schema_version", "entries"}
                or index["schema_version"] != SCHEMA or canonical_bytes(index) != raw):
            raise CleanupError("Archive index schema or canonical encoding differs.")
        objects = {}
        entry_ids = set()
        for entry in index["entries"]:
            if entry["entry_id"] in entry_ids:
                raise CleanupError("Archive contains duplicate entries.")
            entry_ids.add(entry["entry_id"])
            if not entry["scan"]["complete"] or not entry["scan"]["tree_sha256"]:
                raise CleanupError("Archive includes an incomplete source tree.")
            scanned = entry["scan"]
            tree = {"files": scanned["files"], "directories": scanned["directories"]}
            if (hashlib.sha256(canonical_bytes(tree)).hexdigest() != scanned["tree_sha256"]
                    or scanned["file_count"] != len(scanned["files"])
                    or scanned["logical_bytes"] != sum(row["bytes"] for row in scanned["files"])):
                raise CleanupError("Archive source inventory binding differs.")
            paths = set()
            for row in entry["scan"]["files"]:
                _relative(row["path"])
                if row["path"] in paths:
                    raise CleanupError("Archive file path is duplicated.")
                paths.add(row["path"])
                if len(row["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in row["sha256"]):
                    raise CleanupError("Archive object hash is invalid.")
                name = "objects/" + row["sha256"]
                if name in objects and objects[name] != row["bytes"]:
                    raise CleanupError("Archive object sizes disagree.")
                objects[name] = row["bytes"]
            for row in entry["scan"]["directories"]:
                _relative(row["path"])
        names = archive.namelist()
        if len(set(names)) != len(names) or set(names) != {"index.json", *objects}:
            raise CleanupError("Archive content closure differs from its index.")
        for name, size in objects.items():
            if archive.getinfo(name).file_size != size:
                raise CleanupError("Archive object size differs.")
            hasher = hashlib.sha256()
            with archive.open(name) as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    hasher.update(block)
            if hasher.hexdigest() != name.removeprefix("objects/"):
                raise CleanupError("Archive object bytes differ.")
    return {"schema_version": "edara.local-artifact-archive-verification/v1",
        "archive_sha256": archive_hash.hexdigest(), "index_sha256": hashlib.sha256(raw).hexdigest(),
        "file_count": sum(entry["scan"]["file_count"] for entry in index["entries"]),
        "unique_object_count": len(objects), "archive_bytes": path.stat().st_size,
        "source_logical_bytes": sum(entry["scan"]["logical_bytes"] for entry in index["entries"]),
        "all_content_verified": True, "deleted": 0, "index": index}


def prepare_archive(source_root: Path, entries: Sequence[Path], output_dir: Path) -> dict[str, object]:
    source_root, output_dir = _absolute(source_root), _absolute(output_dir)
    _reject_links(source_root)
    if (output_dir.exists() or output_dir.is_relative_to(source_root) or output_dir.is_relative_to(ROOT)
            or not entries or len(set(map(str, entries))) != len(entries)):
        raise CleanupError("Archive output must be a new external directory with unique source entries.")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    _reject_links(output_dir.parent)
    index = {"schema_version": SCHEMA, "entries": []}
    sources = {}
    for path in entries:
        path = _absolute(path)
        if path.parent != source_root:
            raise CleanupError("Archive entries must be direct children of the selected source root.")
        _reject_links(path)
        print("Binding " + str(path), flush=True)
        scan = scan_tree(path, bind_content=True, include_files=True)
        if not scan["complete"]:
            raise CleanupError("Incomplete or protected source tree cannot be archived in this batch.")
        identifier = "archive-" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
        index["entries"].append({"entry_id": identifier, "source_path": str(path), "scan": scan})
        for row in scan["files"]:
            sources.setdefault(row["sha256"], (path / row["path"], row["bytes"]))
    required = sum(size for _path, size in sources.values()) + len(canonical_bytes(index)) * 2
    if shutil.disk_usage(output_dir.parent).free < required + 100_000_000:
        raise CleanupError("Insufficient space to prepare the complete archive.")
    output_dir.mkdir()
    path = output_dir / "artifacts.zip"
    with zipfile.ZipFile(filesystem_path(path), "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6,
                         allowZip64=True) as archive:
        archive.writestr("index.json", canonical_bytes(index))
        for sha, (source, _size) in sorted(sources.items()):
            archive.write(filesystem_path(source), "objects/" + sha)
    report = verify_archive(path)
    for entry in index["entries"]:
        fresh = scan_tree(Path(entry["source_path"]), bind_content=True)
        if fresh["tree_sha256"] != entry["scan"]["tree_sha256"]:
            raise CleanupError("Source tree changed during archive preparation; no deletion is admissible.")
    report["source_unchanged_during_preparation"] = True
    report["activity_status"] = "requires_pre_deletion_check"
    report["scientific_recovery_validation"] = "not_run"
    report["deletion_authorized"] = False
    (output_dir / "archive-verification.json").write_bytes(canonical_bytes(report))
    return report


def restore_archive(path: Path, destination: Path, *, expected_sha256: str,
                    entry_ids: Sequence[str]) -> dict[str, object]:
    verified = verify_archive(path, expected_sha256=expected_sha256)
    destination = _absolute(destination)
    if destination.exists() or not entry_ids or len(set(entry_ids)) != len(entry_ids):
        raise CleanupError("Restoration requires a new directory and unique selected entries.")
    entries = {entry["entry_id"]: entry for entry in verified["index"]["entries"]}
    if not set(entry_ids) <= entries.keys():
        raise CleanupError("Requested restoration entries are absent from the archive.")
    if destination.is_relative_to(ROOT) or any(destination.is_relative_to(Path(entry["source_path"])) for entry in entries.values()):
        raise CleanupError("Restoration cannot write into the repository or an original source tree.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    _reject_links(destination.parent)
    needed = sum(entries[key]["scan"]["logical_bytes"] for key in entry_ids)
    if shutil.disk_usage(destination.parent).free < needed + 100_000_000:
        raise CleanupError("Insufficient space for a complete restoration.")
    destination.mkdir()
    with zipfile.ZipFile(filesystem_path(path)) as archive:
        for identifier in entry_ids:
            _relative(identifier)
            entry = entries[identifier]
            target = destination / identifier
            target.mkdir()
            for row in entry["scan"]["directories"]:
                directory = target / _relative(row["path"])
                directory.mkdir(parents=True, exist_ok=True)
            for row in entry["scan"]["files"]:
                file_path = target / _relative(row["path"])
                with archive.open("objects/" + row["sha256"]) as source, open(filesystem_path(file_path), "xb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
            restored = scan_tree(target, bind_content=True, include_files=True)
            expected = [(row["path"], row["bytes"], row["sha256"]) for row in entry["scan"]["files"]]
            actual = [(row["path"], row["bytes"], row["sha256"]) for row in restored["files"]]
            if (not restored["complete"] or actual != expected
                    or [row["path"] for row in restored["directories"]]
                    != [row["path"] for row in entry["scan"]["directories"]]):
                raise CleanupError("Restored file/directory closure differs from the archive.")
    receipt = {"schema_version": "edara.local-artifact-restore/v1", "archive_sha256": expected_sha256,
        "entry_ids": list(entry_ids), "destination": str(destination), "file_closure_verified": True,
        "scientific_recovery_validation": "not_run", "deleted": 0}
    (destination / "restore-receipt.json").write_bytes(canonical_bytes(receipt))
    return receipt


def restore_original_locations(path: Path, source_root: Path, receipt_path: Path, *,
                               expected_sha256: str, entry_ids: Sequence[str]) -> dict[str, object]:
    """Restore absent original directories without rewriting embedded run paths."""
    verified = verify_archive(path, expected_sha256=expected_sha256)
    source_root, receipt_path = _absolute(source_root), _absolute(receipt_path)
    _reject_links(source_root)
    entries = {entry["entry_id"]: entry for entry in verified["index"]["entries"]}
    if not entry_ids or len(set(entry_ids)) != len(entry_ids) or not set(entry_ids) <= entries.keys():
        raise CleanupError("Original restoration requires unique archived entry IDs.")
    targets = {}
    for identifier in entry_ids:
        target = _absolute(Path(entries[identifier]["source_path"]))
        if target.parent != source_root or target.exists() or target.is_relative_to(ROOT):
            raise CleanupError("Original target must be an absent direct child of the approved source root.")
        if receipt_path.is_relative_to(target):
            raise CleanupError("Restoration receipt cannot be inside a restored run.")
        targets[identifier] = target
    if receipt_path.exists():
        raise CleanupError("Restoration receipt already exists.")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    _reject_links(receipt_path.parent)
    receipt = {"schema_version": "edara.local-artifact-original-restoration/v1",
        "archive_sha256": expected_sha256, "source_root": str(source_root), "results": [],
        "scientific_recovery_validation": "not_run", "overwritten_existing_files": 0}
    with receipt_path.open("xb") as handle:
        handle.write(canonical_bytes(receipt))
    # One runner-owned restoration at a time bounds temporary disk use. Failed
    # sessions remain available for diagnosis; original evidence is never GC'd.
    for identifier in entry_ids:
        session = test_runner.create_test_session(repo_root=ROOT,
            test_root=source_root.parent / "test-sessions")
        outcome = {"entry_id": identifier, "target": str(targets[identifier]), "status": "started"}
        receipt["results"].append(outcome)
        test_runner._atomic_write_json(receipt_path, receipt)
        try:
            restored = session.basetemp / "restore"
            restore_archive(path, restored, expected_sha256=expected_sha256, entry_ids=[identifier])
            temporary_source = _absolute(restored / identifier)
            target = targets[identifier]
            _reject_links(temporary_source)
            _reject_links(source_root)
            if not temporary_source.is_relative_to(_absolute(session.path)) or target.parent != source_root or target.exists():
                raise CleanupError("Original restoration paths changed before the bounded move.")
            os.rename(filesystem_path(temporary_source), filesystem_path(target))
            outcome["status"] = "restored"
            outcome["file_closure_verified"] = True
            test_runner._atomic_write_json(receipt_path, receipt)
            test_runner.finish_test_session(session, exit_code=0)
            test_runner.cleanup_successful_session(session)
        except BaseException:
            # A scratch-cleanup failure cannot undo a completed restoration.
            outcome["status"] = ("restored_cleanup_failed"
                                 if outcome["status"] == "restored" else "failed")
            test_runner._atomic_write_json(receipt_path, receipt)
            if outcome["status"] == "failed":
                test_runner.finish_test_session(session, exit_code=1)
            raise
    return receipt


def _active_source_references(paths: Sequence[Path]) -> list[dict[str, object]]:
    """Return only matching PIDs/path indexes, never process command-line text."""
    if os.name != "nt":
        raise CleanupError("Archived-copy process checks currently require Windows.")
    script = r"""
$ErrorActionPreference = 'Stop'
$targets = @([Console]::In.ReadToEnd() | ConvertFrom-Json)
$matches = @()
foreach ($process in @(Get-CimInstance Win32_Process -ErrorAction Stop)) {
    $command = [string]$process.CommandLine
    if (-not $command) { continue }
    $command = $command.Replace('/', '\')
    for ($index = 0; $index -lt $targets.Count; $index++) {
        $path = [string]$targets[$index]
        $name = [System.IO.Path]::GetFileName($path)
        if ($command.IndexOf($path, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
            $command.IndexOf($name, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $matches += @{pid=$process.ProcessId; path_index=$index}
        }
    }
}
ConvertTo-Json -InputObject @($matches) -Compress
"""
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        input=json.dumps([str(path) for path in paths], ensure_ascii=True), text=True,
        capture_output=True, timeout=30, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise CleanupError("Process reference check failed; disposal is not authorized to proceed.")
    value = json.loads(result.stdout)
    if not isinstance(value, list):
        raise CleanupError("Process reference check returned an invalid result.")
    return value


@contextmanager
def _protected_archive(path: Path):
    """Keep the verified archive readable while Windows denies writes/deletion."""
    if os.name != "nt":
        raise CleanupError("Archived-copy disposal currently requires Windows archive protection.")
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(filesystem_path(path)), 0x80000000, 1, None, 3, 128, None)
    if handle == wintypes.HANDLE(-1).value:
        raise CleanupError("Archive could not be protected from concurrent writes or deletion.")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def delete_archived_copies(review_path: Path, *, review_sha256: str, approved_ids: Sequence[str],
                           inactive_confirmed: bool, receipt_path: Path) -> dict[str, object]:
    """Delete only unchanged, individually approved, fully restored archive copies."""
    raw = review_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != review_sha256:
        raise CleanupError("Approved archived-copy review hash differs.")
    review = json.loads(raw)
    if (review.get("schema_version") != "edara.local-archived-artifact-review/v1"
            or canonical_bytes(review) != raw or inactive_confirmed is not True):
        raise CleanupError("Canonical review and explicit operator inactivity confirmation are required.")
    rows = {row["entry_id"]: row for row in review["entries"]}
    if (len(rows) != len(review["entries"]) or not approved_ids
            or len(set(approved_ids)) != len(approved_ids) or not set(approved_ids) <= rows.keys()):
        raise CleanupError("Unique explicitly approved archive entry IDs are required.")
    source_root, receipt_path = _absolute(Path(review["source_root"])), _absolute(receipt_path)
    _reject_links(source_root)
    if receipt_path.exists() or receipt_path.is_relative_to(ROOT):
        raise CleanupError("Disposal receipt must be a new external file.")
    selected = [rows[key] for key in approved_ids]
    archives = {(row["archive_path"], row["archive_sha256"]) for row in selected}
    if len(archives) != 1:
        raise CleanupError("This batch must retain exactly one complete archive.")
    archive_path, archive_sha256 = next(iter(archives))
    archive_path = _absolute(Path(archive_path))
    _reject_links(archive_path)
    if archive_sha256 != review["archive_sha256"]:
        raise CleanupError("Reviewed archive identity differs.")
    targets = [_absolute(Path(row["absolute_path"])) for row in selected]
    for target in targets:
        if (target.parent != source_root or target.is_relative_to(ROOT)
                or receipt_path.is_relative_to(target) or archive_path.is_relative_to(target)):
            raise CleanupError("Deletion target, receipt or retained archive crosses the approved boundary.")
        _reject_links(target)
    suite_path = review_path.parent / "restore-suite.json"
    suite_raw = suite_path.read_bytes()
    suite = json.loads(suite_raw)
    if (hashlib.sha256(suite_raw).hexdigest() != review["restore_suite_sha256"]
            or suite.get("file_closure_verdict") != "passed" or suite["archive_sha256"] != archive_sha256):
        raise CleanupError("Reviewed restoration suite is missing or changed.")
    restored_rows = [json.loads(line) for line in (review_path.parent / "restore-verification.jsonl").read_text().splitlines()]
    restorations = {row["entry_id"]: row for row in restored_rows}
    if len(restorations) != len(restored_rows) or not set(approved_ids) <= restorations.keys():
        raise CleanupError("Complete per-entry restoration evidence is required.")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    _reject_links(receipt_path.parent)
    with _protected_archive(archive_path):
        verified = verify_archive(archive_path, expected_sha256=archive_sha256)
        index = {entry["entry_id"]: entry for entry in verified["index"]["entries"]}

        def recheck(row, target):
            entry = index.get(row["entry_id"])
            restored = restorations[row["entry_id"]]
            if (entry is None or entry["source_path"] != str(target)
                    or row["tree_sha256"] != entry["scan"]["tree_sha256"]
                    or row["logical_bytes"] != entry["scan"]["logical_bytes"]
                    or not row["restore_file_closure_verified"]
                    or restored.get("verdict") != "passed" or not restored.get("file_closure_verified")
                    or restored["source_tree_sha256"] != row["tree_sha256"]
                    or restored["source_path"] != str(target)):
                raise CleanupError("Reviewed source or per-entry restoration differs from the archive.")
            _reject_links(target)
            fresh = scan_tree(target, bind_content=True)
            if fresh["tree_sha256"] != row["tree_sha256"] or not fresh["complete"]:
                raise CleanupError("Archived source changed or became protected after review.")

        for row, target in zip(selected, targets):
            print("Preflight " + row["entry_id"], flush=True)
            recheck(row, target)
        if _active_source_references(targets):
            raise CleanupError("A process references an approved source; nothing was deleted.")
        receipt = {"schema_version": "edara.local-archived-copy-disposal/v1",
            "review_sha256": review_sha256, "approved_entry_ids": list(approved_ids),
            "operator_confirmed_inactive": True, "retained_archive_path": str(archive_path),
            "retained_archive_sha256": archive_sha256, "results": [],
            "volume_free_bytes_before": shutil.disk_usage(source_root).free}
        with receipt_path.open("xb") as handle:
            handle.write(canonical_bytes(receipt))
            handle.flush()
            os.fsync(handle.fileno())
        for row, target in zip(selected, targets):
            outcome = {"entry_id": row["entry_id"], "path": str(target), "status": "skipped", "logical_bytes_removed": 0}
            receipt["results"].append(outcome)
            try:
                recheck(row, target)
                if _active_source_references([target]):
                    raise CleanupError("Source acquired a process reference after approval.")
                outcome["status"] = "started"
                test_runner._atomic_write_json(receipt_path, receipt)
                # All absolute targets were verified as direct children, with
                # no links/protected contents and unchanged complete identities.
                test_runner._remove_owned_tree(target)
                outcome.update(status="deleted", logical_bytes_removed=row["logical_bytes"])
            except (CleanupError, OSError, subprocess.SubprocessError) as error:
                outcome.update(logical_bytes_removed=None if outcome["status"] == "started" else 0,
                               status="failed", error=str(error))
            test_runner._atomic_write_json(receipt_path, receipt)
            print(row["entry_id"] + " " + outcome["status"], flush=True)
        receipt["volume_free_bytes_after"] = shutil.disk_usage(source_root).free
        receipt["volume_free_bytes_delta"] = receipt["volume_free_bytes_after"] - receipt["volume_free_bytes_before"]
        receipt["retained_archive_verified"] = verify_archive(archive_path, expected_sha256=archive_sha256)["all_content_verified"]
        test_runner._atomic_write_json(receipt_path, receipt)
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--source-root", type=Path, required=True)
    prepare.add_argument("--entry", type=Path, action="append", required=True)
    prepare.add_argument("--output-dir", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--archive", type=Path, required=True)
    verify.add_argument("--archive-sha256", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--archive-sha256", required=True)
    restore.add_argument("--entry-id", action="append", required=True)
    restore.add_argument("--output-dir", type=Path, required=True)
    original = commands.add_parser("restore-original")
    original.add_argument("--archive", type=Path, required=True)
    original.add_argument("--archive-sha256", required=True)
    original.add_argument("--entry-id", action="append", required=True)
    original.add_argument("--source-root", type=Path, required=True)
    original.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare_archive(args.source_root, args.entry, args.output_dir)
    elif args.command == "verify":
        result = verify_archive(args.archive, expected_sha256=args.archive_sha256)
    elif args.command == "restore":
        result = restore_archive(args.archive, args.output_dir, expected_sha256=args.archive_sha256,
                                 entry_ids=args.entry_id)
    else:
        result = restore_original_locations(args.archive, args.source_root, args.receipt,
            expected_sha256=args.archive_sha256, entry_ids=args.entry_id)
    print(json.dumps({key: value for key, value in result.items() if key != "index"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
