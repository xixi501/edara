from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from edara.path_utils import filesystem_path
from ..domain.contracts import BlobRef, FrameworkError


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False,
                       allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def publish_immutable(path: Path, raw: bytes):
    """Publish a flushed inode without replacing a concurrent identical blob."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=filesystem_path(path.parent), prefix=".blob-", delete=False) as handle:
            temporary = handle.name
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(filesystem_path(temporary), filesystem_path(path))
        except FileExistsError:
            pass  # The caller must verify the winning immutable content.
    finally:
        if temporary is not None:
            os.unlink(filesystem_path(temporary))


def check_root(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if part.exists():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise FrameworkError("unsafe_path", "Run paths cannot traverse filesystem links.")
        if (part / ".git").exists() or (part / "pyproject.toml").exists():
            raise FrameworkError("unsafe_path", "Run data must be outside source repositories.")
        if (part / "control" / "agent").is_dir():
            raise FrameworkError("unsafe_path", "New run data cannot be created inside a legacy research run.")
    return path


class Blobs:
    def __init__(self, root: Path):
        self.root = root

    def put(self, value) -> BlobRef:
        raw = canonical(value)
        ref = BlobRef(sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw))
        path = self.root / (ref.sha256 + ".json")
        if path.exists():
            self.get(ref)
        else:
            publish_immutable(path, raw)
            self.get(ref)
        return ref

    def get(self, ref: BlobRef):
        path = self.root / (ref.sha256 + ".json")
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise FrameworkError("corrupt_state", "Blob path is a filesystem link.")
        raw = path.read_bytes()
        if len(raw) != ref.size_bytes or hashlib.sha256(raw).hexdigest() != ref.sha256:
            raise FrameworkError("corrupt_state", "Immutable payload failed its content check.")
        return json.loads(raw)
