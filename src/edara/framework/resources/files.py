"""Immutable scoped files for a reviewed Python/JSON execution."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import re
import stat

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import FrameworkError
from ..domain.execution import ExecutionRequest
from ..storage.blobs import canonical


def safe_relative(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (not name or "\\" in name or ":" in name or path.is_absolute()
            or any(part in {"", ".", ".."} or not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
                   or part.endswith(".") or part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
                   for part in name.split("/"))):
        raise FrameworkError("unsafe_path", "Code paths must be plain relative POSIX paths.")
    return path


def immutable(path: Path, raw: bytes, *, verify_only=False):
    if path.exists():
        if path.is_symlink() or path.read_bytes() != raw:
            raise FrameworkError("identity_conflict", "Prepared input files changed.")
        return
    if verify_only:
        raise FrameworkError("corrupt_state", "An immutable prepared file is missing.")
    atomic_write_bytes(path, raw)


def stage_request(root: Path, request: ExecutionRequest, *, verify_only=False) -> dict:
    if request.implementation.dependencies:
        raise FrameworkError("unsupported_environment", "The initial CPU environment supports the standard library only.")
    entry = safe_relative(request.implementation.entrypoint)
    names = [str(safe_relative(item.path)) for item in request.implementation.files]
    if str(entry) not in names or len({name.lower() for name in names}) != len(names):
        raise FrameworkError("invalid_implementation", "Entrypoint and unique code files must be declared.")
    runner = Path(__file__).parents[1] / "experiments" / "runner.py"
    files = {"code/" + item.path: item.text.encode("utf-8") for item in request.implementation.files}
    files["input/input.json"] = canonical(request.input_data)
    files["runner/runner.py"] = runner.read_bytes()
    for name, raw in files.items():
        immutable(root / name, raw, verify_only=verify_only)
    (root / "output").mkdir(parents=True, exist_ok=True)
    return {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}


def read_outputs(root: Path, limit: int) -> dict[str, bytes]:
    """Bound collection, reject symlinks/special files; this is not disk quota."""
    values = {}
    total = 0
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise FrameworkError("unsafe_output", "Experiment output contains a filesystem link.")
        if path.is_dir():
            continue
        if not stat.S_ISREG(info.st_mode):
            raise FrameworkError("unsafe_output", "Experiment output contains a special file.")
        total += info.st_size
        if total > limit:
            raise FrameworkError("output_limit", "Collected output exceeds the declared byte limit.")
        raw = path.read_bytes()
        if len(raw) != info.st_size:
            raise FrameworkError("unstable_output", "Experiment output changed during collection.")
        values[path.relative_to(root).as_posix()] = raw
    return values
