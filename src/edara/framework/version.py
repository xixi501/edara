"""Portable source and framework-runtime identity for recorded runs."""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys


def source_version() -> str:
    """Bind package-relative Python source bytes and execution dependencies."""
    root = Path(__file__).resolve().parent
    dependencies = {
        name: version(name) for name in (
            "langgraph", "langchain", "langgraph-checkpoint-sqlite", "pydantic",
        )
    }
    identity = {"python": list(sys.version_info[:2]), "dependencies": dependencies}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8"))
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()
