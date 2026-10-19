"""Portable source and framework-runtime identity for recorded runs."""
from __future__ import annotations

import hashlib
from importlib.metadata import requires, version, PackageNotFoundError
import json
from pathlib import Path
import sys

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def _runtime_dependencies() -> dict[str, str]:
    pending = ["langgraph", "langchain", "langgraph-checkpoint-sqlite",
               "pydantic", "packaging"]
    try:
        version("docker")
    except PackageNotFoundError:
        pass  # Core-only installations cannot execute a Docker study.
    else:
        pending.append("docker")
    dependencies = {}
    while pending:
        name = str(canonicalize_name(pending.pop()))
        if name in dependencies:
            continue
        dependencies[name] = version(name)
        for declared in requires(name) or ():
            requirement = Requirement(declared)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                pending.append(requirement.name)
    return dependencies


def source_version() -> str:
    """Bind package-relative Python source bytes and execution dependencies."""
    root = Path(__file__).resolve().parent
    identity = {"python": list(sys.version_info[:3]),
                "dependencies": _runtime_dependencies()}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8"))
    paths = [*root.rglob("*.py"),
             *(root.parent / name for name in ("artifacts.py", "path_utils.py", "errors.py",
                 "agent/model_recovery.py", "llm/transfer_diagnostics.py"))]
    for path in sorted(paths):
        name = path.relative_to(root.parent).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()
