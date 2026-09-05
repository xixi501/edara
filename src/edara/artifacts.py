from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from edara.errors import ArtifactValidationError, ArtifactWriteError
from edara.path_utils import filesystem_path

def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Atomically replace ``path`` with exact bytes in the same directory."""
    if not isinstance(content, bytes):
        raise ArtifactWriteError("Artifact content must be bytes.")

    os.makedirs(_filesystem_path(path.parent), exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=_filesystem_path(path.parent),
            # Keep hash-named control artifacts writable in deep Windows paths.
            prefix=".tmp-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(_filesystem_path(temporary_path), _filesystem_path(path))
    except OSError as exc:
        if temporary_path is not None:
            try:
                os.unlink(_filesystem_path(temporary_path))
            except OSError:
                pass
        raise ArtifactWriteError("Artifact could not be written atomically.") from exc


def _filesystem_path(path: Path) -> str:
    """Return an absolute Windows extended path without changing other hosts."""
    return filesystem_path(path)


def atomic_write_json(path: Path, payload: object) -> None:
    """Serialize JSON and atomically replace ``path`` in the same directory."""
    try:
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ArtifactWriteError("Artifact payload is not valid JSON.") from exc

    atomic_write_bytes(path, encoded)


def read_json_object(path: Path) -> dict[str, object]:
    try:
        with open(_filesystem_path(path), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtifactValidationError("Artifact JSON cannot be read.") from exc
    if not isinstance(payload, dict):
        raise ArtifactValidationError("Artifact root must be an object.")
    return payload

import hashlib

import os

import re

import stat

from dataclasses import dataclass

from pathlib import Path, PurePosixPath

from typing import Mapping

from edara.errors import ArtifactValidationError

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

def _expect_exact_keys(
    payload: Mapping[str, object], expected: set[str], context: str
) -> None:
    if set(payload) != expected:
        raise ArtifactValidationError(f"{context} fields are invalid.")

def _relative_path(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ArtifactValidationError("Artifact path must be a non-empty string.")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ArtifactValidationError("Artifact path must be relative and contained.")
    return value

@dataclass(frozen=True)
class ArtifactDigest:
    path: str
    size_bytes: int
    sha256: str

    @classmethod
    def from_path(cls, root: Path, relative_path: str) -> "ArtifactDigest":
        relative = _relative_path(relative_path)
        root_resolved = root.resolve()
        target = (root / Path(*PurePosixPath(relative).parts)).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise ArtifactValidationError(
                "Checkpoint output escapes the run directory."
            ) from exc
        try:
            mode = os.stat(_filesystem_path(target), follow_symlinks=False).st_mode
            if not stat.S_ISREG(mode):
                raise ArtifactValidationError(
                    "Checkpoint output is missing or not a file."
                )
            digest = hashlib.sha256()
            size = 0
            with open(_filesystem_path(target), "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    size += len(chunk)
                    digest.update(chunk)
        except FileNotFoundError as exc:
            raise ArtifactValidationError(
                "Checkpoint output is missing or not a file."
            ) from exc
        except OSError as exc:
            raise ArtifactValidationError("Checkpoint output cannot be read.") from exc
        return cls(relative, size, digest.hexdigest())

    @classmethod
    def from_payload(cls, payload: object) -> "ArtifactDigest":
        if not isinstance(payload, dict):
            raise ArtifactValidationError("Artifact digest must be an object.")
        _expect_exact_keys(payload, {"path", "sha256", "size_bytes"}, "digest")
        path = _relative_path(payload["path"])
        size = payload["size_bytes"]
        digest = payload["sha256"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ArtifactValidationError("Artifact size is invalid.")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ArtifactValidationError("Artifact SHA-256 is invalid.")
        return cls(path, size, digest)

    def to_payload(self) -> dict[str, object]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    def verify(self, root: Path) -> None:
        actual = self.from_path(root, self.path)
        if actual.size_bytes != self.size_bytes or actual.sha256 != self.sha256:
            raise ArtifactValidationError("Checkpoint output content has changed.")
