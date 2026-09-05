"""Read-only local artifact inventory and explicitly approved session cleanup.

Unowned directories and historical evidence are inventory entries, never implicit
deletion candidates. The first executable class is the existing runner's owned,
successful scratch session. Every deletion additionally binds the entire tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edara.path_utils import filesystem_path, logical_path
from tools import test_runner

INVENTORY_SCHEMA = "edara.local-artifact-inventory/v1"
PROPOSAL_SCHEMA = "edara.local-artifact-cleanup-proposal/v1"
RECEIPT_SCHEMA = "edara.local-artifact-cleanup-receipt/v1"
PROTECTED_NAMES = frozenset({".git", "benchamark", "release-worktrees"})
PROTECTED_FILES = frozenset({"config.yaml", "credentials.json", "id_rsa", "id_ed25519"})


class CleanupError(ValueError):
    """A candidate cannot be identified or safely collected."""


def canonical_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode()


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(logical_path(path)))


def _reject_links(path: Path) -> None:
    target = _absolute(path)
    cursor = Path(target.anchor)
    for part in target.parts[1:]:
        cursor /= part
        info = os.lstat(filesystem_path(cursor))
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise CleanupError("Path contains a symlink, junction or reparse point.")


def _children(path: Path) -> list[Path]:
    with os.scandir(filesystem_path(path)) as entries:
        return sorted((logical_path(item.path) for item in entries), key=lambda p: str(p).casefold())


def scan_tree(path: Path, *, bind_content: bool = False, include_files: bool = False) -> dict[str, object]:
    """Count logical bytes without following links; hash only reviewed classes."""
    root = _absolute(path)
    stack = [root]
    files: list[dict[str, object]] = []
    directories: list[dict[str, object]] = []
    issues: list[str] = []
    protected: list[str] = []
    hardlinks = 0
    latest = 0
    while stack:
        current = stack.pop()
        relative = current.relative_to(root).as_posix()
        try:
            info = os.lstat(filesystem_path(current))
            latest = max(latest, info.st_mtime_ns)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                issues.append("reparse:" + relative)
                continue
            if current.name in PROTECTED_NAMES or current.name in PROTECTED_FILES or current.name.startswith(".env"):
                protected.append(relative)
                continue
            if stat.S_ISDIR(info.st_mode):
                directories.append({"path": relative, "device": info.st_dev,
                                    "inode": info.st_ino, "mtime_ns": info.st_mtime_ns})
                stack.extend(_children(current))
                continue
            if not stat.S_ISREG(info.st_mode):
                issues.append("not_regular:" + relative)
                continue
            hardlinks += int(info.st_nlink > 1)
            item = {"path": relative, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns,
                    "device": info.st_dev, "inode": info.st_ino}
            if bind_content:
                hasher = hashlib.sha256()
                with open(filesystem_path(current), "rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        hasher.update(chunk)
                after = os.stat(filesystem_path(current), follow_symlinks=False)
                if (after.st_size, after.st_mtime_ns, after.st_ino) != (info.st_size, info.st_mtime_ns, info.st_ino):
                    issues.append("changed_during_scan:" + relative)
                item["sha256"] = hasher.hexdigest()
            files.append(item)
        except OSError as error:
            issues.append(f"unreadable:{relative}:{type(error).__name__}")
    files.sort(key=lambda row: row["path"])
    directories.sort(key=lambda row: row["path"])
    result = {"logical_bytes": sum(row["bytes"] for row in files), "file_count": len(files),
            "latest_mtime_ns": latest, "hardlinked_files": hardlinks,
            "complete": not issues and not protected, "issues": sorted(issues),
            "protected_subtrees": sorted(protected),
            "tree_sha256": _digest({"files": files, "directories": directories}) if bind_content and not issues and not protected else None,
            "estimated_reclaimable_bytes": None,
            "space_estimate_note": "Logical bytes only; allocation, hardlinks and concurrent volume changes require post-delete measurement."}
    if include_files:
        result.update(files=files, directories=directories)
    return result


def _pid_active(pid: object) -> bool | None:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False if ctypes.get_last_error() == 87 else None
        try:
            code = wintypes.DWORD()
            return code.value == 259 if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) else None
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return None


def _owned_success(repo: Path, test_root: Path, path: Path) -> dict[str, object]:
    _reject_links(path)
    try:
        marker, lease = test_runner._validated_owned_session(
            repo_root=repo, test_root=test_root, session_path=path)
    except test_runner.TestWorkspaceError as error:
        raise CleanupError(str(error)) from error
    if lease["state"] != "completed" or lease["exit_code"] != 0:
        raise CleanupError("Failed, interrupted or active session must be preserved.")
    if _pid_active(lease.get("owner_pid")) is not False:
        raise CleanupError("Session owner is active or its process status is unknown.")
    return {"marker_sha256": _digest(marker), "lease_sha256": _digest(lease)}


def inspect_entry(repo: Path, path: Path, *, test_root: Path | None = None) -> dict[str, object]:
    path = _absolute(path)
    recommendation = "review_required"
    reason = "Ownership, reference closure and historical evidence have not been proven disposable."
    binding = None
    if path.name in PROTECTED_NAMES:
        recommendation, reason = "preserve", "Protected benchmark, Git metadata or existing worktree."
    if test_root is not None:
        try:
            binding = _owned_success(repo, test_root, path)
            recommendation = "propose_delete"
            reason = "Inactive runner-owned successful scratch session; no deletion is authorized until this exact proposal is approved."
        except (CleanupError, OSError) as error:
            recommendation, reason = "preserve", str(error)
    scan = scan_tree(path, bind_content=binding is not None)
    if not scan["complete"]:
        recommendation = "review_required" if recommendation != "preserve" else "preserve"
    identity = {"path": str(path), "repo": str(_absolute(repo))}
    return {"entry_id": "artifact-" + _digest(identity)[:16], "path": str(path),
            "category": "test_session" if test_root else "unclassified_local_artifact",
            "test_root": None if test_root is None else str(_absolute(test_root)),
            "recommendation": recommendation, "reason": reason,
            "ownership": binding, "reference_check": "runner_owned_successful_scratch" if binding else "unresolved",
            "recoverability": "Tests can regenerate scratch; deletion of these bytes is irreversible." if binding else "not_established",
            **scan}


def review_terminal_test_session(repo: Path, path: Path, *, test_root: Path) -> dict[str, object]:
    """Bind disposable test diagnostics for individual review, outside normal GC.

    A failed test remains failed. Selecting this category for exact approval
    explicitly discards its scratch diagnostics, not its test source or verdict.
    Running, unknown, protected and unreadable sessions remain ineligible.
    """
    path = _absolute(path)
    row = inspect_entry(repo, path, test_root=test_root)
    row.update(category="reviewed_test_session", diagnostic_loss="Original scratch diagnostics cannot be recovered after deletion.")
    try:
        _reject_links(path)
        marker, lease = test_runner._validated_owned_session(
            repo_root=repo, test_root=test_root, session_path=path)
        exit_code = lease.get("exit_code")
        if (type(exit_code) is not int or (lease["state"] == "completed") != (exit_code == 0)
                or _pid_active(lease.get("owner_pid")) is not False):
            raise CleanupError("Session is not consistently terminal with an inactive owner.")
        if not row["complete"]:
            raise CleanupError("Protected or incomplete test tree needs separate review.")
        scan = scan_tree(path, bind_content=True)
        if not scan["complete"]:
            raise CleanupError("Test tree became incomplete during content binding.")
        row.update(scan)
        row.update(ownership={"marker_sha256": _digest(marker), "lease_sha256": _digest(lease)},
            terminal_state=lease["state"], exit_code=exit_code, recommendation="propose_delete",
            reason="Inactive owned test scratch explicitly proposed for disposal, including failed-test diagnostics; exact D-CLEAN approval is still required.",
            reference_check="runner_owned_test_scratch; external diagnostic references require user review",
            recoverability="Test source remains; fixtures can be rerun, but this attempt's scratch diagnostics will be lost.")
    except (CleanupError, OSError, test_runner.TestWorkspaceError) as error:
        row.update(recommendation="preserve", reason=str(error), ownership=None)
    return row


def review_test_sessions(repo: Path, test_root: Path, *, progress=None) -> dict[str, object]:
    test_root = _absolute(test_root)
    parent = test_root / test_runner._repo_id(repo)
    _reject_links(parent)
    rows = []
    for path in _children(parent):
        if progress:
            progress("Reviewing " + str(path))
        rows.append(review_terminal_test_session(repo, path, test_root=test_root))
    rows.sort(key=lambda row: (-row["logical_bytes"], row["path"]))
    return {"schema_version": INVENTORY_SCHEMA, "repo_root": str(_absolute(repo)),
            "scan_roots": [str(test_root)], "entries": rows, "deletion_authorized": False}


def _reinspect(repo: Path, row: Mapping[str, object]) -> dict[str, object]:
    if row.get("test_root") is None:
        raise CleanupError("This executor requires an owned test-session root.")
    if row["category"] == "test_session":
        inspect = inspect_entry
    elif row["category"] == "reviewed_test_session":
        inspect = review_terminal_test_session
    else:
        raise CleanupError("This executor only accepts explicitly reviewed test scratch.")
    return inspect(repo, Path(row["path"]), test_root=Path(row["test_root"]))


def inventory(repo: Path, roots: Sequence[Path], *, progress: Callable[[str], None] | None = None) -> dict[str, object]:
    entries: list[dict[str, object]] = []
    visited: set[str] = set()
    for root in roots:
        root = _absolute(root)
        _reject_links(root)
        for child in _children(root):
            if str(child) in visited:
                continue
            visited.add(str(child))
            if progress:
                progress("Inspecting " + str(child))
            # Only the runner's exact repo/session hierarchy can establish ownership.
            if child.name.startswith("test-sessions") and child.is_dir():
                repo_dir = child / test_runner._repo_id(repo)
                if repo_dir.is_dir():
                    _reject_links(repo_dir)
                    for session in _children(repo_dir):
                        entries.append(inspect_entry(repo, session, test_root=child))
                    for other in _children(child):
                        if other != repo_dir:
                            entries.append(inspect_entry(repo, other))
                    continue
            entries.append(inspect_entry(repo, child))
    entries.sort(key=lambda row: (-row["logical_bytes"], row["path"]))
    return {"schema_version": INVENTORY_SCHEMA, "repo_root": str(_absolute(repo)),
            "scan_roots": [str(_absolute(root)) for root in roots], "entries": entries,
            "deletion_authorized": False}


def proposal(report: Mapping[str, object]) -> dict[str, object]:
    if report.get("schema_version") != INVENTORY_SCHEMA:
        raise CleanupError("Unsupported inventory.")
    return {"schema_version": PROPOSAL_SCHEMA, "repo_root": report["repo_root"],
            "inventory_sha256": _digest(report), "approval_gate": "D-CLEAN",
            "entries": [row for row in report["entries"] if row["recommendation"] == "propose_delete" and row["complete"]],
            "deletion_authorized": False}


def duplicate_pdf_inventory(root: Path, *, progress: Callable[[str], None] | None = None) -> dict[str, object]:
    """Find byte-identical PDF copies without treating referenced copies as waste."""
    root = _absolute(root)
    _reject_links(root)
    stack = [root]
    groups: dict[str, list[dict[str, object]]] = {}
    issues = []
    count = 0
    while stack:
        path = stack.pop()
        try:
            _reject_links(path)
            if path.name in PROTECTED_NAMES:
                continue
            before = os.lstat(filesystem_path(path))
            if stat.S_ISDIR(before.st_mode):
                stack.extend(_children(path))
                continue
            if path.suffix.casefold() != ".pdf" or not stat.S_ISREG(before.st_mode):
                continue
            hasher = hashlib.sha256()
            with open(filesystem_path(path), "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    hasher.update(chunk)
            after = os.lstat(filesystem_path(path))
            identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
            if identity(before) != identity(after):
                raise CleanupError("File changed while hashing.")
            row = {"path": str(path), "size_bytes": before.st_size, "mtime_ns": before.st_mtime_ns,
                   "device": before.st_dev, "inode": before.st_ino, "link_count": before.st_nlink}
            groups.setdefault(hasher.hexdigest(), []).append(row)
            count += 1
            if progress and count % 100 == 0:
                progress(f"Verified {count} PDF file identities")
        except (OSError, CleanupError) as error:
            issues.append({"path": str(path), "error": type(error).__name__})
    duplicate_groups = [{"sha256": sha, "files": sorted(rows, key=lambda row: row["path"]),
                         "duplicate_logical_bytes": rows[0]["size_bytes"] * (len(rows) - 1)}
                        for sha, rows in groups.items() if len(rows) > 1]
    duplicate_groups.sort(key=lambda row: (-row["duplicate_logical_bytes"], row["sha256"]))
    return {"schema_version": "edara.local-pdf-duplicate-inventory/v1", "root": str(root),
            "files_scanned": count, "unique_content_count": len(groups), "issues": issues,
            "total_logical_bytes": sum(row["size_bytes"] for rows in groups.values() for row in rows),
            "duplicate_logical_bytes": sum(row["duplicate_logical_bytes"] for row in duplicate_groups),
            "groups": duplicate_groups, "deletion_authorized": False,
            "reference_closure": "not_verified", "estimated_reclaimable_bytes": None,
            "recommendation": "Preserve existing paths until a complete, verified archive and exact deletion approval exist."}


def execute_approved(proposal_path: Path, *, manifest_sha256: str,
                     approved_ids: Sequence[str], receipt_path: Path) -> dict[str, object]:
    raw = proposal_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise CleanupError("Approved proposal hash differs.")
    data = json.loads(raw)
    if data.get("schema_version") != PROPOSAL_SCHEMA or canonical_bytes(data) != raw:
        raise CleanupError("Proposal schema or canonical encoding differs.")
    if not approved_ids or len(set(approved_ids)) != len(approved_ids):
        raise CleanupError("Explicit unique approved entry IDs are required.")
    entries = {row["entry_id"]: row for row in data["entries"]}
    if len(entries) != len(data["entries"]) or not set(approved_ids) <= set(entries):
        raise CleanupError("Approved entries differ from the proposal.")
    repo = Path(data["repo_root"])
    for identifier in approved_ids:
        row = entries[identifier]
        fresh = _reinspect(repo, row)
        if fresh != row or fresh["recommendation"] != "propose_delete":
            raise CleanupError("Candidate changed after approval; nothing was deleted.")
        if _absolute(receipt_path).is_relative_to(_absolute(Path(row["path"]))):
            raise CleanupError("Receipt cannot be stored in a deletion target.")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt = {"schema_version": RECEIPT_SCHEMA, "manifest_sha256": manifest_sha256,
               "approved_entry_ids": list(approved_ids), "results": []}
    # Write an exclusive initial receipt before any destructive operation.
    with receipt_path.open("xb") as handle:
        handle.write(canonical_bytes(receipt))
        handle.flush()
        os.fsync(handle.fileno())
    for identifier in approved_ids:
        row = entries[identifier]
        path = Path(row["path"])
        before = shutil.disk_usage(path.anchor).free
        outcome = {"entry_id": identifier, "path": row["path"], "status": "skipped",
                   "reason": None, "logical_bytes_removed": 0, "volume_free_bytes_delta": 0}
        receipt["results"].append(outcome)
        try:
            fresh = _reinspect(repo, row)
            if fresh != row:
                raise CleanupError("Candidate changed before its deletion.")
            outcome["status"] = "started"
            test_runner._atomic_write_json(receipt_path, receipt)
            test_runner._remove_owned_tree(path)
            outcome.update(status="deleted", logical_bytes_removed=row["logical_bytes"])
        except (CleanupError, OSError, test_runner.TestWorkspaceError) as error:
            outcome.update(logical_bytes_removed=None if outcome["status"] == "started" else 0,
                           status="failed", reason=str(error))
        outcome["volume_free_bytes_delta"] = shutil.disk_usage(path.anchor).free - before
        test_runner._atomic_write_json(receipt_path, receipt)
    return receipt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("inventory")
    scan.add_argument("--repo", type=Path, required=True)
    scan.add_argument("--root", type=Path, action="append", required=True)
    scan.add_argument("--output-dir", type=Path, required=True)
    review = commands.add_parser("review-tests")
    review.add_argument("--repo", type=Path, required=True)
    review.add_argument("--test-root", type=Path, required=True)
    review.add_argument("--output-dir", type=Path, required=True)
    execute = commands.add_parser("execute")
    execute.add_argument("--manifest", type=Path, required=True)
    execute.add_argument("--manifest-sha256", required=True)
    execute.add_argument("--approved-id", action="append", required=True)
    execute.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in {"inventory", "review-tests"}:
            if _absolute(args.output_dir).is_relative_to(_absolute(args.repo)):
                raise CleanupError("Private inventory must be written outside the repository.")
            progress = lambda msg: print(msg, file=sys.stderr, flush=True)
            report = (inventory(args.repo, args.root, progress=progress) if args.command == "inventory"
                      else review_test_sessions(args.repo, args.test_root, progress=progress))
            proposed = proposal(report)
            args.output_dir.mkdir(parents=True, exist_ok=False)
            for name, value in (("inventory.json", report), ("deletion-proposal.json", proposed)):
                (args.output_dir / name).write_bytes(canonical_bytes(value))
            print(json.dumps({"inventory_entries": len(report["entries"]), "proposed_entries": len(proposed["entries"]),
                              "proposal_sha256": _digest(proposed), "output_dir": str(args.output_dir), "deleted": 0}))
        else:
            print(json.dumps(execute_approved(args.manifest, manifest_sha256=args.manifest_sha256,
                  approved_ids=args.approved_id, receipt_path=args.receipt), ensure_ascii=True))
        return 0
    except (CleanupError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"Artifact cleanup refused: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
