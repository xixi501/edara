from __future__ import annotations

import os
from pathlib import Path

def filesystem_path(path: Path | str) -> str:
    """Return an absolute path accepted by Windows long-path filesystem APIs.

    The returned value is an operating-system access path only. Artifact
    manifests must continue to serialize logical relative paths, never the
    Windows extended namespace.
    """

    raw = os.fspath(path)
    if os.name == "nt" and raw.startswith("\\\\?\\"):
        return raw
    absolute = os.path.abspath(raw)
    if os.name != "nt":
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def logical_path(path: Path | str) -> Path:
    """Remove only the Windows extended namespace used for filesystem I/O."""

    raw = os.fspath(path)
    if os.name == "nt" and raw.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + raw[8:])
    if os.name == "nt" and raw.startswith("\\\\?\\"):
        return Path(raw[4:])
    return Path(raw)
