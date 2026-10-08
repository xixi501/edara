"""Formal execution preflight for the standalone E-DARA runtime."""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .environment_probe import validate_summary

SCHEMA = "edara.runtime-preflight/v1"
EXPERIMENT_PROBE_SCHEMA = "edara.experiment-image-probe/v1"

_PROBE_CODE = (
    "import importlib.metadata as m,importlib.util,json,sys;"
    "print(json.dumps({"
    "'python':sys.version.split()[0],"
    "'numpy':m.version('numpy'),"
    "'scipy':m.version('scipy') if importlib.util.find_spec('scipy') else None"
    "},sort_keys=True))"
)


def probe_experiment_image(config: Mapping[str, object]) -> dict[str, object]:
    analysis = config.get("analysis")
    if not isinstance(analysis, Mapping):
        raise ValueError("Experiment image probe requires an analysis configuration.")
    container = analysis.get("container")
    if not isinstance(container, Mapping):
        raise ValueError("Experiment image probe requires a frozen container.")
    image = container.get("image")
    if not isinstance(image, str) or re.fullmatch(r"(?:[\w./:-]+@)?sha256:[0-9a-f]{64}", image) is None:
        raise ValueError("Experiment image identity is not frozen.")
    command = [
        str(container["executable"]),
        "--context",
        str(container["context"]),
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        "none",
        "--user",
        "65532:65532",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--cpus",
        str(container["cpus"]),
        "--memory",
        str(container["memory_bytes"]),
        "--memory-swap",
        str(container["memory_bytes"]),
        "--pids-limit",
        str(container["pids_limit"]),
        "--entrypoint",
        "python",
        image,
        "-I",
        "-c",
        _PROBE_CODE,
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Experiment image probe could not run.") from error
    if completed.returncode != 0:
        raise ValueError("Experiment image probe failed: " + (completed.stderr or "").strip()[-500:])
    try:
        versions = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("Experiment image probe returned invalid JSON.") from error
    if not isinstance(versions, dict) or set(versions) != {
            "python", "numpy", "scipy"}:
        raise ValueError("Experiment image probe fields differ.")
    if any(not isinstance(version, str) or not version for version in versions.values()):
        raise ValueError("Analysis image requires Python, numpy and scipy.")
    return {"schema_version": EXPERIMENT_PROBE_SCHEMA, "image": image, "versions": versions}


def build_preflight(summary: Mapping[str, object], *, require_formal_executor: bool = True,
                    campaign_ready: bool | None = None,
                    model_call_recovery: Mapping[str, object] | None = None,
                    experiment_probe: Mapping[str, object] | None = None) -> dict[str, object]:
    """Turn environment facts into an explicit runtime decision.

    A missing container is a pending resource state.  It never causes a
    formal experiment to silently fall back to host execution.
    """
    checked = validate_summary(summary)
    container = checked.get("container")
    available = isinstance(container, Mapping) and container.get("status") == "available"
    reasons: list[str] = []
    if require_formal_executor and not available:
        reasons.append("docker_unavailable")
    if campaign_ready is False:
        reasons.append("campaign_missing")
    if experiment_probe is not None and experiment_probe.get("schema_version") != EXPERIMENT_PROBE_SCHEMA:
        reasons.append("experiment_image_probe_invalid")
    status = "ready" if (available or not require_formal_executor) else "resources_pending"
    if campaign_ready is False or "experiment_image_probe_invalid" in reasons:
        status = "resources_pending"
    if model_call_recovery is not None:
        from .model_recovery import validate_policy
        validate_policy(model_call_recovery)
    return {
        "schema_version": SCHEMA,
        "status": status,
        "formal_executor": "docker" if available else "pending",
        "campaign": ("bound" if campaign_ready else "pending" if campaign_ready is False else "not_checked"),
        "reasons": reasons,
        "resource_summary": checked,
        "experiment_image": (None if experiment_probe is None else dict(experiment_probe)),
        "model_call_recovery": {
            "status": "disabled" if model_call_recovery is None else "enabled",
            "retry_delays_seconds": ([] if model_call_recovery is None
                                    else list(model_call_recovery["retry_delays_seconds"])),
            "automatic_retry": (model_call_recovery is not None and
                model_call_recovery["schema_version"] == "edara.agent-model-recovery-policy/v2"),
        },
    }
