from __future__ import annotations

import os
import tempfile
from pathlib import Path
from edara.errors import ArtifactWriteError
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
