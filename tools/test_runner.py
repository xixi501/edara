"""Run pytest inside a bounded, self-identifying workspace.

The runner owns only sessions carrying its exact marker and lease.  It never
collects or removes historical E-DARA runtime directories.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat as stat_module
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edara.path_utils import filesystem_path


SESSION_SCHEMA = "edara.test-session/v1"
LEASE_SCHEMA = "edara.test-session-lease/v1"
GC_SCHEMA = "edara.test-session-gc/v1"
MARKER_NAME = ".session.json"
LEASE_NAME = ".lease.json"
# New sessions use twelve hexadecimal characters to preserve enough Windows
# path budget for deeply nested hash-bound artifacts.  Sixteen-character IDs
# remain readable so previously retained sessions and GC approvals stay valid.
SESSION_ID_PATTERN = re.compile(r"(?:[0-9a-f]{12}|[0-9a-f]{16})\Z")
REPO_ID_PATTERN = re.compile(r"r-[0-9a-f]{12}\Z")


class TestWorkspaceError(RuntimeError):
    """Raised when a test workspace cannot be proven safe."""


@dataclass(frozen=True)
class TestSession:
    repo_root: Path
    test_root: Path
    repo_id: str
    session_id: str
    path: Path

    @property
    def basetemp(self) -> Path:
        return self.path / "p"

    @property
    def runtime_root(self) -> Path:
        return self.path / "r"

    @property
    def os_temp(self) -> Path:
        return self.path / "t"


def _canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _atomic_write_json(path: Path, value: object) -> None:
    os.makedirs(_native_os_path(path.parent), exist_ok=True)
    temporary = path.with_name(f".w-{uuid.uuid4().hex[:8]}")
    data = _canonical_json_bytes(value)
    try:
        with open(_native_os_path(temporary), "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(_native_os_path(temporary), _native_os_path(path))
    finally:
        if os.path.exists(_native_os_path(temporary)):
            os.unlink(_native_os_path(temporary))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    with open(_native_os_path(path), "rb") as handle:
        return _sha256_bytes(handle.read())


def _resolve(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _identity(path: Path) -> str:
    normalized = os.path.normcase(str(_resolve(path)))
    return _sha256_bytes(normalized.encode("utf-8"))


def _native_os_path(path: Path) -> str:
    """Return an absolute OS path that keeps Windows long-path semantics."""
    return filesystem_path(_resolve(path))


def _repo_id(repo_root: Path) -> str:
    return f"r-{_identity(repo_root)[:12]}"


def _is_reparse_point(path: Path) -> bool:
    try:
        path_stat = os.lstat(_native_os_path(path))
    except OSError as exc:
        raise TestWorkspaceError(f"cannot inspect path: {path}") from exc
    attributes = getattr(path_stat, "st_file_attributes", 0)
    reparse_flag = getattr(path_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat_module.S_ISLNK(path_stat.st_mode) or bool(attributes & reparse_flag)


def _tree_has_reparse_point(root: Path) -> bool:
    if _is_reparse_point(root):
        return True
    for current, directories, files in os.walk(
        _native_os_path(root), followlinks=False
    ):
        current_path = Path(current)
        for name in [*directories, *files]:
            if _is_reparse_point(current_path / name):
                return True
    return False


def _remove_owned_tree(path: Path) -> None:
    """Remove a validated owned tree, including read-only copied fixtures."""

    def retry_readonly(function, candidate, error) -> None:
        if not isinstance(error, PermissionError):
            raise error
        os.chmod(candidate, stat_module.S_IWRITE)
        function(candidate)

    native_path = _native_os_path(path)
    if sys.version_info >= (3, 12):
        shutil.rmtree(native_path, onexc=retry_readonly)
        return

    def retry_readonly_legacy(function, candidate, error_info) -> None:
        retry_readonly(function, candidate, error_info[1])

    shutil.rmtree(native_path, onerror=retry_readonly_legacy)


def configured_test_root(
    env: Mapping[str, str] | None = None,
    *,
    temporary_root: Path | None = None,
    repo_root: Path | None = None,
) -> Path:
    environment = os.environ if env is None else env
    configured = environment.get("EDARA_TEST_ROOT")
    if configured:
        return _resolve(Path(configured))
    if temporary_root is not None:
        base = temporary_root
    elif os.name == "nt" and repo_root is not None:
        resolved_repo = _resolve(repo_root)
        if not resolved_repo.anchor:
            raise TestWorkspaceError("repository drive cannot be resolved")
        return _resolve(
            Path(resolved_repo.anchor) / "E-DARA-local" / "test-sessions"
        )
    else:
        base = Path(tempfile.gettempdir())
    return _resolve(base / "edara-tests")


def create_test_session(
    *, repo_root: Path, test_root: Path, session_id: str | None = None
) -> TestSession:
    resolved_repo = _resolve(repo_root)
    resolved_root = _resolve(test_root)
    identifier = uuid.uuid4().hex[:12] if session_id is None else session_id
    if not SESSION_ID_PATTERN.fullmatch(identifier):
        raise TestWorkspaceError(
            "session ID must be 12 or 16 lowercase hexadecimal chars"
        )
    repo_id = _repo_id(resolved_repo)
    session_path = resolved_root / repo_id / identifier
    if not _is_within(session_path, resolved_root):
        raise TestWorkspaceError("test session escapes configured test root")
    if os.path.exists(_native_os_path(session_path)):
        raise TestWorkspaceError("test session path already exists")
    os.makedirs(_native_os_path(session_path))
    session = TestSession(
        repo_root=resolved_repo,
        test_root=resolved_root,
        repo_id=repo_id,
        session_id=identifier,
        path=session_path,
    )
    marker = {
        "repo_id": repo_id,
        "repo_root_identity": _identity(resolved_repo),
        "schema_version": SESSION_SCHEMA,
        "session_id": identifier,
        "test_root_identity": _identity(resolved_root),
    }
    lease = {
        "exit_code": None,
        "owner_pid": os.getpid(),
        "schema_version": LEASE_SCHEMA,
        "session_id": identifier,
        "state": "running",
    }
    _atomic_write_json(session_path / MARKER_NAME, marker)
    _atomic_write_json(session_path / LEASE_NAME, lease)
    os.makedirs(_native_os_path(session.basetemp))
    os.makedirs(_native_os_path(session.runtime_root))
    os.makedirs(_native_os_path(session.os_temp))
    return session


def finish_test_session(session: TestSession, *, exit_code: int) -> None:
    lease_path = session.path / LEASE_NAME
    try:
        with open(_native_os_path(lease_path), encoding="utf-8") as handle:
            lease = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TestWorkspaceError("test session lease cannot be read") from exc
    if lease.get("schema_version") != LEASE_SCHEMA:
        raise TestWorkspaceError("test session lease schema is invalid")
    if lease.get("session_id") != session.session_id:
        raise TestWorkspaceError("test session lease identity changed")
    if lease.get("owner_pid") != os.getpid() or lease.get("state") != "running":
        raise TestWorkspaceError("test session lease is not owned by this runner")
    lease["exit_code"] = int(exit_code)
    lease["state"] = "completed" if exit_code == 0 else "failed"
    _atomic_write_json(lease_path, lease)


def _validated_owned_session(
    *, repo_root: Path, test_root: Path, session_path: Path
) -> tuple[dict[str, object], dict[str, object]]:
    resolved_repo = _resolve(repo_root)
    resolved_root = _resolve(test_root)
    resolved_session = _resolve(session_path)
    if not _is_within(resolved_session, resolved_root):
        raise TestWorkspaceError("candidate session escapes configured test root")
    if resolved_session.parent.parent != resolved_root:
        raise TestWorkspaceError("candidate session is not at the owned depth")
    if not REPO_ID_PATTERN.fullmatch(resolved_session.parent.name):
        raise TestWorkspaceError("candidate repository ID is invalid")
    if not SESSION_ID_PATTERN.fullmatch(resolved_session.name):
        raise TestWorkspaceError("candidate session ID is invalid")
    if _tree_has_reparse_point(resolved_session):
        raise TestWorkspaceError("candidate session contains a reparse point")
    marker_path = resolved_session / MARKER_NAME
    lease_path = resolved_session / LEASE_NAME
    try:
        with open(_native_os_path(marker_path), encoding="utf-8") as handle:
            marker = json.load(handle)
        with open(_native_os_path(lease_path), encoding="utf-8") as handle:
            lease = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TestWorkspaceError("candidate marker or lease cannot be read") from exc
    expected_marker = {
        "repo_id": _repo_id(resolved_repo),
        "repo_root_identity": _identity(resolved_repo),
        "schema_version": SESSION_SCHEMA,
        "session_id": resolved_session.name,
        "test_root_identity": _identity(resolved_root),
    }
    if marker != expected_marker:
        raise TestWorkspaceError("candidate marker identity is invalid")
    if lease.get("schema_version") != LEASE_SCHEMA:
        raise TestWorkspaceError("candidate lease schema is invalid")
    if lease.get("session_id") != resolved_session.name:
        raise TestWorkspaceError("candidate lease identity is invalid")
    if lease.get("state") == "running":
        raise TestWorkspaceError("candidate session has an active lease")
    if lease.get("state") not in {"completed", "failed"}:
        raise TestWorkspaceError("candidate lease state is unknown")
    return marker, lease


def cleanup_successful_session(session: TestSession) -> None:
    _, lease = _validated_owned_session(
        repo_root=session.repo_root,
        test_root=session.test_root,
        session_path=session.path,
    )
    if lease.get("owner_pid") != os.getpid():
        raise TestWorkspaceError("automatic cleanup owner PID changed")
    if lease.get("state") != "completed" or lease.get("exit_code") != 0:
        raise TestWorkspaceError("only a successful session can be auto-cleaned")
    _remove_owned_tree(session.path)


def build_gc_manifest(*, repo_root: Path, test_root: Path) -> dict[str, object]:
    resolved_repo = _resolve(repo_root)
    resolved_root = _resolve(test_root)
    candidates: list[dict[str, object]] = []
    repo_dir = resolved_root / _repo_id(resolved_repo)
    if repo_dir.is_dir() and not _is_reparse_point(repo_dir):
        for entry in sorted(repo_dir.iterdir(), key=lambda path: path.name):
            if not entry.is_dir() or _is_reparse_point(entry):
                continue
            try:
                _, lease = _validated_owned_session(
                    repo_root=resolved_repo,
                    test_root=resolved_root,
                    session_path=entry,
                )
            except TestWorkspaceError:
                continue
            if lease.get("state") != "completed" or lease.get("exit_code") != 0:
                continue
            candidates.append(
                {
                    "lease_sha256": _sha256_file(entry / LEASE_NAME),
                    "marker_sha256": _sha256_file(entry / MARKER_NAME),
                    "relative_path": f"{repo_dir.name}/{entry.name}",
                }
            )
    return {
        "candidates": candidates,
        "repo_id": _repo_id(resolved_repo),
        "repo_root_identity": _identity(resolved_repo),
        "schema_version": GC_SCHEMA,
        "test_root_identity": _identity(resolved_root),
    }


def execute_gc_manifest(
    *,
    repo_root: Path,
    test_root: Path,
    manifest_path: Path,
    manifest_sha256: str,
) -> list[str]:
    with open(_native_os_path(manifest_path), "rb") as handle:
        raw = handle.read()
    if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
        raise TestWorkspaceError("GC manifest SHA-256 is invalid")
    if _sha256_bytes(raw) != manifest_sha256:
        raise TestWorkspaceError("GC manifest bytes do not match approved SHA-256")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TestWorkspaceError("GC manifest cannot be decoded") from exc
    expected = build_gc_manifest(repo_root=repo_root, test_root=test_root)
    if manifest != expected:
        raise TestWorkspaceError("GC candidates or identities changed after approval")
    resolved_root = _resolve(test_root)
    removed: list[str] = []
    for candidate in manifest["candidates"]:
        relative = Path(candidate["relative_path"])
        if relative.is_absolute() or len(relative.parts) != 2:
            raise TestWorkspaceError("GC candidate path is unsafe")
        session_path = _resolve(resolved_root / relative)
        _validated_owned_session(
            repo_root=repo_root,
            test_root=resolved_root,
            session_path=session_path,
        )
        if _sha256_file(session_path / MARKER_NAME) != candidate["marker_sha256"]:
            raise TestWorkspaceError("GC candidate marker changed")
        if _sha256_file(session_path / LEASE_NAME) != candidate["lease_sha256"]:
            raise TestWorkspaceError("GC candidate lease changed")
        _remove_owned_tree(session_path)
        removed.append(candidate["relative_path"])
    return removed


def _validate_pytest_args(args: Sequence[str]) -> list[str]:
    values = list(args)
    if values and values[0] == "--":
        values = values[1:]
    for value in values:
        if value == "--basetemp" or value.startswith("--basetemp="):
            raise TestWorkspaceError("--basetemp is owned by the E-DARA test runner")
    return values or ["tests", "-q"]


def run_pytest(
    *,
    repo_root: Path,
    test_root: Path,
    pytest_args: Sequence[str],
    base_env: Mapping[str, str] | None = None,
) -> int:
    session = create_test_session(repo_root=repo_root, test_root=test_root)
    args = _validate_pytest_args(pytest_args)
    environment = dict(os.environ if base_env is None else base_env)
    environment.update(
        {
            "EDARA_TEST_ROOT": str(session.test_root),
            "EDARA_TEST_SESSION_ROOT": str(session.path),
            "EDARA_RUNTIME_ROOT": str(session.runtime_root),
            "TEMP": str(session.os_temp),
            "TMP": str(session.os_temp),
            "TMPDIR": str(session.os_temp),
        }
    )
    # Always exercise the checkout under test.  A globally installed E-DARA
    # package can otherwise shadow ``src/edara`` and make a green or red test
    # result describe a different source tree.
    source_root = str(repo_root / "src")
    existing_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = source_root + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    command = [
        sys.executable,
        "-m",
        "pytest",
        *args,
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(session.basetemp),
    ]
    try:
        result = subprocess.run(
            command,
            cwd=session.repo_root,
            env=environment,
            check=False,
        )
    except OSError:
        finish_test_session(session, exit_code=127)
        raise
    finish_test_session(session, exit_code=result.returncode)
    if result.returncode == 0:
        try:
            cleanup_successful_session(session)
        except TestWorkspaceError as exc:
            print(f"successful test session retained: {exc}", file=sys.stderr)
    else:
        print(f"failed test session retained at {session.path}", file=sys.stderr)
    return int(result.returncode)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="run pytest in a bounded session")
    run.add_argument("pytest_args", nargs=argparse.REMAINDER)
    gc = subparsers.add_parser("gc", help="list or execute safe session cleanup")
    gc.add_argument("--execute", action="store_true")
    gc.add_argument("--manifest", type=Path)
    gc.add_argument("--manifest-sha256")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    repo_root = Path(__file__).resolve().parents[1]
    test_root = configured_test_root(repo_root=repo_root)
    try:
        if args.command == "run":
            return run_pytest(
                repo_root=repo_root,
                test_root=test_root,
                pytest_args=args.pytest_args,
            )
        if args.execute:
            if args.manifest is None or args.manifest_sha256 is None:
                raise TestWorkspaceError(
                    "GC execution requires --manifest and --manifest-sha256"
                )
            removed = execute_gc_manifest(
                repo_root=repo_root,
                test_root=test_root,
                manifest_path=args.manifest,
                manifest_sha256=args.manifest_sha256,
            )
            print(json.dumps({"removed": removed}, ensure_ascii=True, sort_keys=True))
            return 0
        if args.manifest is not None or args.manifest_sha256 is not None:
            raise TestWorkspaceError("GC approval arguments require --execute")
        sys.stdout.buffer.write(
            _canonical_json_bytes(
                build_gc_manifest(repo_root=repo_root, test_root=test_root)
            )
        )
        return 0
    except (OSError, TestWorkspaceError) as exc:
        print(f"test workspace error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
