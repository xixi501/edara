"""Acceptance driver boundaries, using offline ports and the actual native runtime."""
import json

from edara.agent import runtime
import runtime_fixture as f
from tools.validate_stage0 import main


def test_stage0_driver_stops_before_fulltext_and_keeps_auditable_report(tmp_path, monkeypatch):
    topic = tmp_path/'topic.md'
    topic.write_text('# Diffusion correction\nStudy test-time stability with frozen weights.', encoding='utf-8')
    config = tmp_path/'config.json'
    config.write_text(json.dumps(f.configuration('evidence-prefix')), encoding='utf-8')
    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    assert main(['--live', '--config', str(config), '--topic', str(topic), '--run-dir', str(tmp_path/'run'),
                 '--output', str(tmp_path/'report')]) == 0
    report = json.loads((tmp_path/'report/report.json').read_text(encoding='utf-8'))
    assert report['verdict'] == 'passed' and report['audit']['verdict'] == 'passed'
    assert report['status']['status'] == 'paused'
    assert report['status']['reason_code'] == 'stage0_acceptance_boundary'
    assert report['decisions'] and report['sources']
    assert all(a['action_type'] != 'literature.fulltext.acquire' for a in report['attempts'])
    export = json.loads((tmp_path/'report/agent-export.json').read_text(encoding='utf-8'))
    assert export['completeness'] == 'incomplete' and export['completion'] is None
    assert (tmp_path/'report/report.html').is_file()
