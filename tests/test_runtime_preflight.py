import hashlib

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.environment_probe import SCHEMA
from edara.agent.runtime_preflight import (
    SCHEMA as PREFLIGHT_SCHEMA,
    build_preflight,
    probe_experiment_image,
)


def summary(container):
    body = {"schema_version": SCHEMA, "host": {}, "disk": {}, "container": container,
            "gpu": {}, "model_candidates": []}
    body["probe_sha256"] = hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    return body


def test_docker_available_allows_formal_runtime():
    result = build_preflight(summary({"status": "available", "stdout": "27.0"}))
    assert result["schema_version"] == PREFLIGHT_SCHEMA
    assert result["status"] == "ready"
    assert result["formal_executor"] == "docker"


def test_docker_unavailable_is_pending_without_host_fallback():
    result = build_preflight(summary({"status": "unavailable", "reason": "permission"}))
    assert result["status"] == "resources_pending"
    assert result["formal_executor"] == "pending"
    assert "docker_unavailable" in result["reasons"]


def test_tampered_summary_is_rejected():
    value = summary({"status": "available"})
    value["container"] = {"status": "unavailable"}
    with pytest.raises(ValueError, match="identity"):
        build_preflight(value)


def test_missing_campaign_is_reported_before_live_execution():
    result = build_preflight(summary({"status": "available"}), campaign_ready=False)
    assert result["status"] == "resources_pending"
    assert result["campaign"] == "pending"
    assert "campaign_missing" in result["reasons"]


def test_frozen_experiment_image_versions_must_match(monkeypatch):
    expected = {
        "python": "3.13.5", "numpy": "2.1.3", "torch": "2.6.0+cpu",
        "diffusers": "0.40.0", "safetensors": "0.8.0", "pillow": "12.3.0",
    }
    config = {
        "exploration": {
            "container": {
                "executable": "docker", "context": "desktop-linux",
                "image": "sha256:" + "a" * 64, "cpus": 4,
                "memory_bytes": 4294967296, "pids_limit": 256,
            },
            "resource_summary": {"experiment_container": dict(expected)},
        }
    }
    completed = type("Completed", (), {
        "returncode": 0,
        "stdout": __import__("json").dumps(expected),
        "stderr": "",
    })()
    monkeypatch.setattr("edara.agent.runtime_preflight.subprocess.run",
                        lambda *args, **kwargs: completed)
    result = probe_experiment_image(config)
    assert result["versions"] == expected
    config["exploration"]["resource_summary"]["experiment_container"]["torch"] = "2.5.0"
    with pytest.raises(ValueError, match="versions differ"):
        probe_experiment_image(config)
