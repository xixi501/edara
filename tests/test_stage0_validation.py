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


def test_stage1_driver_stops_after_reviewed_atoms(tmp_path, monkeypatch):
    topic = tmp_path/'topic.md'
    topic.write_text('# Diffusion correction\nStudy test-time stability with frozen weights.', encoding='utf-8')
    config = tmp_path/'config.json'
    config.write_text(json.dumps(f.configuration('evidence-prefix')), encoding='utf-8')
    monkeypatch.setattr(runtime, 'build_live_ports', f.build_ports)
    assert main(['--live', '--boundary', 'stage1', '--config', str(config), '--topic', str(topic),
                 '--run-dir', str(tmp_path/'run'), '--output', str(tmp_path/'report')]) == 0
    report = json.loads((tmp_path/'report/report.json').read_bytes())
    assert report['schema_version'] == 'edara.research-prefix-observation/v1'
    assert report['audit']['verdict'] == 'passed'
    assert report['status']['reason_code'] == 'stage1_acceptance_boundary'
    assert any(a['action_type'] == 'literature.atom.review' for a in report['attempts'])
    assert all(not a['action_type'].startswith('evidence.') for a in report['attempts'])
    assert any(s['artifact']['schema_version'] == 'edara.technical-atom-set/v3' for s in report['sources'])
