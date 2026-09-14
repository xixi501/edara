"""Small, side-effect-free probe used before choosing an experiment."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Mapping

from .contracts import canonical_json_bytes

SCHEMA = "edara.execution-resource-summary/v1"


def _command(command: list[str], *, timeout: float = 5.0) -> dict[str, object]:
    try:
        completed = subprocess.run(command, capture_output=True, text=True,
                                   timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "reason": type(exc).__name__}
    if completed.returncode != 0:
        return {"status": "unavailable", "reason": "exit_" + str(completed.returncode),
                "stderr": completed.stderr[-500:]}
    return {"status": "available", "stdout": completed.stdout.strip()[-1000:]}


def probe_environment(*, resource_root: str | Path = "D:/E-DARA-local/resources") -> dict[str, object]:
    """Return facts only; unknown hardware is never inferred from the host OS."""
    root = Path(resource_root)
    disk = shutil.disk_usage(root.drive + "\\" if root.drive else root)
    docker = _command(["docker", "version", "--format", "{{.Server.Version}}"])
    nvidia = _command(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])
    candidates = []
    if root.exists():
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.casefold() in {".safetensors", ".ckpt", ".pt", ".bin"}:
                try:
                    candidates.append({"path": str(path), "size_bytes": path.stat().st_size})
                except OSError:
                    continue
            if len(candidates) >= 200:
                break
    body = {
        "schema_version": SCHEMA,
        "host": {"platform": platform.platform(), "python": platform.python_version()},
        "disk": {"root": str(root), "free_bytes": disk.free, "total_bytes": disk.total},
        "container": docker,
        "gpu": nvidia,
        "model_candidates": candidates,
    }
    body["probe_sha256"] = hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    return body


def validate_summary(value: Mapping[str, object]) -> dict[str, object]:
    if value.get("schema_version") != SCHEMA or not isinstance(value.get("probe_sha256"), str):
        raise ValueError("Resource summary schema is invalid.")
    body = dict(value)
    probe = body.pop("probe_sha256")
    expected = hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    if probe != expected:
        raise ValueError("Resource summary identity differs from its content.")
    return dict(value)
