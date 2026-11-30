"""HTTP read snapshots share work, preserve results and observe later writes."""
from __future__ import annotations

import json
import sqlite3

from fastapi.testclient import TestClient

from edara.framework.execution.read_scope import read_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy import tree_store
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research import reviews
from edara.framework.research.models import VersionRequest
from edara.framework.research.service import ResearchService
from edara.framework.ui.server import Workspace, create_app
from edara.framework.ui.workbench_api import workbench_snapshot
from tests.framework.test_research_versions import research, idea_request, approve


TREE_CONFIG = {"mode": "fake", "authorization_scope": "research_preparation",
    "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "preparation_ready"}}


def _chain(research, label):
    db, svc, contract = research
    first = idea_request(contract, artifact="idea-" + label, key="idea-" + label)
    idea = svc.create_version(first.model_copy(update={"payload": {
        **first.payload, "prediction": "Observe the controlled outcome under route " + label}}))
    assert approve(db, svc, idea)["qualification"] == "eligible"
    method = svc.create_version(VersionRequest(artifact_id="method-" + label, kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method-" + label, reason="Design this exact qualified Idea",
        execution_context={"source": "test", "actor": "designer"},
        payload={"title": "Bounded method", "steps": ["Compare the conditions under route " + label],
            "validation": ["Estimate the declared observable."], "required_evidence": ["e1"]}))
    assert approve(db, svc, method)["qualification"] == "eligible"
    proposal = svc.create_version(VersionRequest(artifact_id="proposal-" + label, kind="proposal", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(method["version_id"],),
        idempotency_key="proposal-" + label, reason="Present this exact reviewed Method",
        execution_context={"source": "test", "actor": "editor"},
        payload={"title": "Bounded prospective comparison", "problem": "The contrast remains unresolved.",
            "gap": "A controlled comparison is missing.", "idea": "Compare the declared conditions.",
            "method": method["payload"]["steps"], "validation": method["payload"]["validation"],
            "rq_coverage": {"rq-1": "direct"},
            "claims": [{"section": "problem", "text": "The source observation motivates this comparison.", "evidence_ids": ["e1"]}]}))
    assert approve(db, svc, proposal)["qualification"] == "eligible"
    return idea, method, proposal


def _history(research, *, chains='ABCDEF'):
    db, _, contract = research
    values = [_chain(research, label) for label in chains]
    runtime = RuntimeService(db.conn); runtime.initialize()
    _ensure_mandate(db.conn, contract['version_id'])
    tree_store.ensure_tree_schema(db.conn)
    body = json.dumps({'historical_body': 'fixed historical body ' * 400})
    with db.transaction() as conn:
        for index in range(400):
            conn.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (f'history-{index:04}', 'fixture', 'historical_diagnostic', 'p2', 'done', body, body, 'fixture'))
    return values


def _trace(monkeypatch):
    original, statements = Workspace.connect, []
    def connect(workspace):
        conn = original(workspace)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(Workspace, 'connect', connect)
    return statements


def test_actual_http_large_history_reuses_scientific_reads_without_changing_projection(research, monkeypatch):
    db, _, _ = research
    _history(research)
    before = list(db.conn.iterdump())
    workspace = Workspace(db.path.parent)
    # The uncached reference retains the deliberate existing-transaction rule.
    with sqlite3.connect(db.path.as_uri() + '?mode=ro', uri=True) as reference:
        reference.row_factory = sqlite3.Row
        reference.execute('PRAGMA query_only=ON'); reference.execute('BEGIN')
        expected = workbench_snapshot(reference)
    statements = _trace(monkeypatch)
    with TestClient(create_app([db.path.parent])) as client:
        response = client.get('/api/runs/' + workspace.run_id + '/workbench-state')
        assert response.status_code == 200, response.text
        assert response.json() == json.loads(json.dumps(expected))
    assert len(statements) < 6000  # The original HTTP path used over 56,000 statements.
    source_reads = [sql for sql in statements if sql.startswith('SELECT e.*,p.raw_sha256')]
    assert len(source_reads) <= 6
    assert list(db.conn.iterdump()) == before


def test_exact_version_gate_does_not_load_other_versions_review_packets(research, monkeypatch):
    db, service, _ = research
    chains = _history(research, chains='AB')
    target = chains[0][0]
    expected = service.eligibility(target['version_id'])
    expected_bundle = expected['review_bundle_id']
    original, loaded = reviews.get_bundle, []
    def tracked(conn, identity):
        loaded.append(identity)
        return original(conn, identity)
    monkeypatch.setattr(reviews, 'get_bundle', tracked)
    with read_scope(db.conn):
        assert service.eligibility(target['version_id']) == expected
    assert loaded and set(loaded) == {expected_bundle}


def test_topic_picker_uses_one_read_snapshot_and_preserves_summary(research, monkeypatch):
    db, _, _ = research
    _history(research)
    workspace = Workspace(db.path.parent)
    original = Workspace.connect
    def uncached(instance):
        conn = original(instance)
        conn.execute('BEGIN')
        return conn
    monkeypatch.setattr(Workspace, 'connect', uncached)
    expected = workspace.summary()
    monkeypatch.setattr(Workspace, 'connect', original)
    statements = _trace(monkeypatch)
    before = list(db.conn.iterdump())
    with TestClient(create_app([db.path.parent])) as client:
        response = client.get('/api/runs')
        assert response.status_code == 200
        assert response.json() == {'runs': [json.loads(json.dumps(expected))]}
    assert len(statements) < 6000
    assert len([s for s in statements if s.startswith('SELECT e.*,p.raw_sha256')]) <= 6
    assert list(db.conn.iterdump()) == before


def test_workbench_does_not_replay_full_ledger_verification_but_verify_ledger_does(research, monkeypatch):
    from edara.framework.policy import verify_ledger
    db, _, _ = research
    _history(research, chains='A')
    original, invocations = verify_ledger.verify_connection, []
    def checked(*args, **kwargs):
        invocations.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(verify_ledger, 'verify_connection', checked)
    with TestClient(create_app([db.path.parent])) as client:
        response = client.get('/api/runs/'+Workspace(db.path.parent).run_id+'/workbench-state')
        assert response.status_code == 200
    assert not invocations
    report = verify_ledger.verify_ledger(db.path.parent, full=True)
    assert invocations and report['ok'] and 'research_versions' in report['summary']


def test_next_http_read_observes_other_connection_gate_control_and_budget_changes(research):
    db, service, contract = research
    chain = _chain(research, 'A')
    RuntimeService(db.conn).initialize()
    execution = RuntimeService(db.conn).submit({'kind': 'policy', 'policy_run_id': 'fixed-run'},
        idempotency_key='initial-execution', budget_microusd=1000, config={'mode': 'fake'})
    prefix = '/api/runs/' + Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        first = client.get(prefix + '/workbench-state').json()
        assert first['budget']['limit_microusd'] == 1000
        assert first['runtime']['executions'][0]['desired_control'] == 'run'
        other = Database(db.path)
        try:
            runtime = RuntimeService(other.conn)
            runtime.control(execution['execution_id'], 'pause', expected_control_revision=0, idempotency_key='pause-between-reads')
            runtime.grant('topic', 100, idempotency_key='fixture-budget-update')
            current = ResearchService(other.conn).create_version(idea_request(contract, artifact=chain[0]['artifact_id'],
                head=chain[0]['version_id'], key='revision-between-reads', payload={**chain[0]['payload'],
                    'prediction': 'A changed prospective observable requires a new independent Review.'}))
        finally:
            other.close()
        before = list(db.conn.iterdump())
        second = client.get(prefix + '/workbench-state').json()
        assert second['budget']['limit_microusd'] == 1100
        assert second['runtime']['executions'][0]['desired_control'] == 'pause'
        assert second['runtime']['executions'][0]['control_revision'] == 1
        versions = {version['version_id']: version for version in second['research']['artifacts']}
        assert versions[current['version_id']]['eligibility']['qualification'] == 'undetermined'
        assert versions[chain[1]['version_id']]['eligibility']['qualification'] == 'stale'
        assert list(db.conn.iterdump()) == before


def test_recent_steps_http_is_bounded_summary_with_original_details_available(research, monkeypatch):
    db, _, _ = research
    body = json.dumps({'saved_input': 'fixed immutable observation ' * 5000})
    with db.transaction() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
            "observation_sha256 TEXT, action TEXT, role TEXT, decision_json TEXT, status TEXT, "
            "error TEXT, result_json TEXT, observation_json TEXT, created_at TEXT)"
        )
        for index in range(30):
            conn.execute('INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,'
                'action,decision_json,status,result_json,observation_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (f'step-{index:02}', 'fixed-run', index, f'step-{index:02}', 'fixed-hash', 'inspect', body, 'done', body, body, 'fixture'))
    before = list(db.conn.iterdump())
    statements = _trace(monkeypatch)
    prefix = '/api/runs/' + Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        response = client.get(prefix + '/policy/recent-steps')
        assert response.status_code == 200
        recent = response.json()['recent_steps']
        assert [item['step_id'] for item in recent] == [f'step-{index:02}' for index in range(29, 9, -1)]
        assert len(response.content) < 6000
        assert len(statements) < 12
        assert all('observation_json' not in item and 'result_json' not in item for item in recent)
        detail = client.get(prefix + '/policy/decisions/step-29').json()
        assert detail['observation'] == json.loads(body) and detail['result'] == json.loads(body)
    assert list(db.conn.iterdump()) == before


def test_disk_summary_cache_survives_restart_with_zero_sql_and_invalidates_on_write(research, tmp_path, monkeypatch):
    """Persistent summary cache serves fresh Workspace instances with zero SQLite opens and invalidates immediately on DB mutation."""
    db, _, _ = research
    cache_dir = tmp_path / "summary_cache"
    ws1 = Workspace(db.path.parent, summary_cache_dir=cache_dir)
    first = ws1.summary()
    assert (cache_dir / f"{ws1.run_id}.json").is_file()

    # Simulate cold server restart with a brand-new Workspace object: must hit disk cache with ZERO SQLite queries.
    ws2 = Workspace(db.path.parent, summary_cache_dir=cache_dir)
    statements = _trace(monkeypatch)
    second = ws2.summary()
    assert second == first
    assert len(statements) == 0

    # Mutate research.db and verify cache invalidates immediately on the next summary() call.
    db.event("workbench", "summary_cache_invalidation_probe", ws2.run_id, {"reason": "test"})
    third = ws2.summary()
    assert len(statements) > 0
    assert third["run_id"] == first["run_id"]

