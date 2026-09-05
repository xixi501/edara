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
