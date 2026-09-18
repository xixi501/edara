import hashlib
import json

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


@pytest.mark.parametrize('target', ['evidence-prefix', 'proposal-prefix', 'exploratory-experiment'])
def test_cli_preflight_requires_experiment_resources_only_for_experiments(tmp_path, monkeypatch, target):
    from edara.agent.cli import execute, parser
    from edara.agent.runtime_config import template
    import edara.agent.campaign_budget as campaign
    import edara.agent.runtime_preflight as preflight

    config = template(target)
    config['campaign'] = {'fixture': True}
    config_path = tmp_path / 'config.json'
    config_path.write_text(json.dumps(config), encoding='utf-8')
    summary_path = tmp_path / 'summary.json'
    summary_path.write_text(json.dumps(summary({'status': 'unavailable'})), encoding='utf-8')
    monkeypatch.setattr(campaign, 'read_campaign_report', lambda _: {'remaining_cny': '10'})
    probes = []

    def probe(value):
        probes.append(value)
        raise ValueError('No analysis image configured.')

    monkeypatch.setattr(preflight, 'probe_experiment_image', probe)
    result, code = execute(parser().parse_args([
        'preflight', '--config', str(config_path), '--summary', str(summary_path)]))
    if target == 'exploratory-experiment':
        assert code == 2 and len(probes) == 1
        assert 'experiment_image_unavailable' in result['reasons']
        assert 'docker_unavailable' in result['reasons']
    else:
        assert code == 0 and result['status'] == 'ready'
        assert not probes and not result.get('warnings')
        assert result['experiment_image'] is None
        assert 'English paper' not in config['research']['intent']


def test_frozen_analysis_image_requires_fixed_python_libraries(monkeypatch):
    expected = {
        "python": "3.13.5", "numpy": "2.1.3", "scipy": "1.15.3",
    }
    config = {
        "analysis": {
            "container": {
                "executable": "docker", "context": "desktop-linux",
                "image": "sha256:" + "a" * 64, "cpus": 4,
                "memory_bytes": 4294967296, "pids_limit": 256,
            },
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
    completed.stdout = __import__("json").dumps(dict(expected, scipy=None))
    with pytest.raises(ValueError, match="requires Python, numpy and scipy"):
        probe_experiment_image(config)
