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


@pytest.mark.parametrize('enabled', [False, True])
def test_preflight_reports_explicit_model_recovery_without_enabling_legacy_config(enabled):
    from edara.agent.model_recovery import DEFAULT_POLICY
    policy = DEFAULT_POLICY if enabled else None
    result = build_preflight(summary({'status': 'available'}), model_call_recovery=policy)
    assert result['status'] == 'ready'
    assert result['model_call_recovery'] == {
        'status': 'enabled' if enabled else 'disabled',
        'retry_delays_seconds': [5, 30] if enabled else [], 'automatic_retry': False}


@pytest.mark.parametrize('target', ['evidence-prefix', 'proposal-prefix', 'exploratory-experiment'])
def test_public_configs_explicitly_allow_bounded_recovery_and_legacy_config_remains_valid(target):
    from pathlib import Path
    from edara.agent.model_recovery import AUTOMATIC_POLICY
    from edara.agent.runtime_config import validate_config
    config = json.loads((Path(__file__).resolve().parents[1] / 'configs' / (target + '.json')).read_text())
    assert config['model_call_recovery'] == AUTOMATIC_POLICY
    # Public templates have no live billing or local resources. Validate their
    # recovery contract in the supported offline fixture profile.
    config['network']['mode'] = 'offline'
    assert validate_config(config)['model_call_recovery'] == AUTOMATIC_POLICY
    config.pop('model_call_recovery')
    assert 'model_call_recovery' not in validate_config(config)


@pytest.mark.parametrize('target', ['evidence-prefix', 'proposal-prefix', 'exploratory-experiment'])
def test_cli_preflight_requires_experiment_resources_only_for_experiments(tmp_path, monkeypatch, target):
    from edara.agent.cli import execute, parser
    from edara.agent.runtime_config import template
    import edara.agent.campaign_budget as campaign
    import edara.agent.runtime_preflight as preflight

    config = template(target)
    from edara.agent.model_recovery import DEFAULT_POLICY
    config['model_call_recovery'] = DEFAULT_POLICY
    config['campaign'] = {'fixture': True}
    config_path = tmp_path / 'config.json'
    config_path.write_text(json.dumps(config), encoding='utf-8')
    summary_path = tmp_path / 'summary.json'
    summary_path.write_text(json.dumps(summary({'status': 'unavailable'})), encoding='utf-8')
    monkeypatch.setattr(campaign, 'read_campaign_report', lambda _: {'remaining_cny': '10'})
    monkeypatch.setattr('edara.pdf_process.parser_runtime_preflight',
                        lambda _: {'status': 'available'})
    probes = []

    def probe(value):
        probes.append(value)
        raise ValueError('No analysis image configured.')

    monkeypatch.setattr(preflight, 'probe_experiment_image', probe)
    result, code = execute(parser().parse_args([
        'preflight', '--config', str(config_path), '--summary', str(summary_path)]))
    assert result['model_call_recovery'] == {
        'status': 'enabled', 'retry_delays_seconds': [5, 30], 'automatic_retry': False}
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


def test_new_template_preflight_reports_automatic_recovery():
    from edara.agent.runtime_config import template, validate_config
    from edara.agent.model_recovery import AUTOMATIC_POLICY
    config = template()
    assert config['model_call_recovery'] == AUTOMATIC_POLICY
    report = build_preflight(summary({'status': 'available'}), model_call_recovery=config['model_call_recovery'])
    assert report['model_call_recovery']['automatic_retry'] is True
    config['network']['mode'] = 'offline'
    config.pop('model_call_recovery')
    assert 'model_call_recovery' not in validate_config(config)
