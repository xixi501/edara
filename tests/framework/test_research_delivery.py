"""Incomplete progress is deliverable without changing science or liabilities."""
import json
import sqlite3
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.delivery import export, load, snapshot, render_html
from edara.framework.policy.loop import PolicyLoop
from edara.framework.research.service import ResearchService
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_research_versions import research, idea_request, approve


def test_incomplete_delivery_preserves_draft_review_and_budget(research, tmp_path):
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    approve(db, service, first)
    draft = service.create_version(idea_request(contract, head=first['version_id'], key='revision',
        payload={**first['payload'], 'prediction': 'The measured contrast changes, but this revision is unreviewed.'}))
    before = list(db.conn.iterdump())
    report = load(db.path.parent)
    assert report['topic_contract'] == contract
    versions = {v['version_id']: v for v in report['artifacts']}
    assert report['delivery_status'] == 'partial'
    assert report['qualified_plan_version_ids'] == []
    assert versions[draft['version_id']]['payload'] == draft['payload']
    assert versions[draft['version_id']]['eligibility']['qualification'] == 'undetermined'
    assert versions[first['version_id']]['payload'] == first['payload']
    assert versions[first['version_id']]['evidence'] == first['evidence']
    assert report['reviews'][0]['binding']['version_id'] == first['version_id']
    assert report['reviews'][0]['attempts']
    assert report['topic_budget'] == RuntimeService(db.conn).budget()
    one = export(db.path.parent, tmp_path / 'deliveries')
    two = export(db.path.parent, tmp_path / 'deliveries')
    assert one == two
    assert json.loads(Path(one['json']).read_text()) == report
    assert list(db.conn.iterdump()) == before


@pytest.mark.parametrize('fault', ['outcome_unknown', 'budget_exceeded'])
def test_delivery_does_not_mask_unknown_or_budget_stop(research, fault):
    db, service, contract = research
    service.create_version(idea_request(contract))
    with pytest.raises(FrameworkError):
        with execution_scope(db, kind='test', budget_microusd=100_000):
            operations, prepared = _prepare(db)
            operations.claim('op-1')
            operations.record_failure('op-1', 1, FrameworkError('outcome_unknown', 'Response lost'))
            raise FrameworkError(fault, 'Original control boundary')
    before = RuntimeService(db.conn).budget()
    result = load(db.path.parent)
    assert result['topic_budget'] == before
    assert result['topic_budget']['unknown_hold_microusd'] > 0
    assert result['delivery_status'] == 'partial'
    assert operations.get('op-1')['transport_status'] == 'outcome_unknown'
    assert len(operations.get('op-1')['attempts']) == 1


def test_delivery_is_readonly_and_handles_unavailable_qualification(research, monkeypatch):
    db, service, contract = research
    draft = service.create_version(idea_request(contract))
    def broken(*args, **kwargs):
        raise FrameworkError('fixture_projection_unavailable', 'Cannot calculate qualification')
    monkeypatch.setattr(ResearchService, 'eligibility', broken)
    before = list(db.conn.iterdump())
    result = load(db.path.parent)
    version = next(v for v in result['artifacts'] if v['version_id'] == draft['version_id'])
    assert version['payload'] == draft['payload'] and version['eligibility'] is None
    assert result['diagnostics'][0]['code'] == 'fixture_projection_unavailable'
    assert result['qualified_plan_version_ids'] == []
    assert list(db.conn.iterdump()) == before


def test_cli_and_http_delivery_use_same_readonly_view(research, tmp_path, capsys):
    from edara.framework.policy.cli import main
    from edara.framework.ui.server import create_app
    from fastapi.testclient import TestClient
    db, service, contract = research
    service.create_version(idea_request(contract, payload={**idea_request(contract).payload,
        'title': '<script>unsafe()</script>'}))
    before = list(db.conn.iterdump())
    assert main(['deliver', '--workspace', str(db.path.parent), '--output', str(tmp_path / 'out')]) == 0
    receipt = json.loads(capsys.readouterr().out)
    saved = json.loads(Path(receipt['json']).read_text())
    with TestClient(create_app([db.path.parent])) as client:
        run_id = client.get('/api/runs').json()['runs'][0]['run_id']
        endpoint = f'/api/runs/{run_id}/research-delivery'
        assert client.get(endpoint).json() == saved
        page = client.get(endpoint + '?format=html')
        assert page.status_code == 200 and page.text == render_html(saved)
        assert '<script>unsafe()' not in page.text and '&lt;script&gt;' in page.text
        assert client.get(endpoint + '?format=xml').status_code == 422
    assert list(db.conn.iterdump()) == before


@pytest.mark.parametrize('status', ['inconclusive', 'needs_user_decision', 'dispatch_failed', 'paused_budget'])
def test_policy_exit_delivers_without_changing_outcome(research, monkeypatch, status):
    db, service, contract = research
    service.create_version(idea_request(contract))
    loop = PolicyLoop(db.path.parent, None, None, mode='fake', budget_microusd=100_000)
    def finish():
        loop._record_run()
        if status == 'paused_budget':
            raise FrameworkError('budget_exceeded', 'No further authorized spend')
        return loop._run_status(status)
    monkeypatch.setattr(loop, '_run', finish)
    result = loop.run()
    assert result['status'] == status
    report = json.loads(Path(result['delivery']['json']).read_text())
    assert report['policy_run']['status'] == status
    assert report['delivery_status'] == 'partial'
    assert report['execution']['budget']['settled_cost_microusd'] == 0


def test_delivery_write_error_preserves_original_failure(research, monkeypatch):
    from edara.framework.policy import delivery
    db, _, _ = research
    loop = PolicyLoop(db.path.parent, None, None, mode='fake', budget_microusd=100_000)
    def fail():
        loop._record_run()
        raise ValueError('Original dispatch failure')
    def disk_full(*args, **kwargs):
        raise OSError('No space for delivery')
    monkeypatch.setattr(loop, '_run', fail)
    monkeypatch.setattr(delivery, 'export', disk_full)
    result = loop.run()
    assert result['status'] == 'dispatch_failed' and result['error'] == 'Original dispatch failure'
    assert result['delivery_error']['message'] == 'No space for delivery'


def test_empty_legacy_database_needs_no_schema_migration(tmp_path):
    path = tmp_path / 'research.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE legacy (value TEXT)')
        conn.execute("INSERT INTO legacy VALUES ('retained')")
    original = path.read_bytes()
    value = load(tmp_path)
    assert value['artifacts'] == [] and value['delivery_status'] == 'partial'
    assert path.read_bytes() == original


def test_qualified_plan_exports_exact_lineage_without_executing_it(research):
    from tests.framework.experiment_fixture import setup
    db, _, _ = research
    _, plan, proposal, _ = setup(research)
    before = list(db.conn.iterdump())
    value = load(db.path.parent)
    assert value['qualified_plan_version_ids'] == [plan['version_id']]
    saved = next(v for v in value['artifacts'] if v['version_id'] == plan['version_id'])
    assert saved['payload'] == plan['payload']
    assert saved['dependencies'] == plan['dependencies']
    assert any(d['version_id'] == proposal['version_id'] for d in saved['dependencies'])
    assert value['delivery_status'] == 'qualified_plan_available'
    assert list(db.conn.iterdump()) == before


def test_exports_never_overwrite_a_changed_delivery(research, tmp_path):
    db, _, _ = research
    receipt = export(db.path.parent, tmp_path / 'out')
    path = Path(receipt['json'])
    path.write_text('An independently changed local file')
    with pytest.raises(FrameworkError, match='Frozen bytes changed'):
        export(db.path.parent, tmp_path / 'out')
    assert path.read_text() == 'An independently changed local file'
