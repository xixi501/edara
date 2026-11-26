"""Public DFS setup is explicit; read routes cannot opt a historical Topic in."""
import hashlib

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.ui.policy_worker import PolicyWorkerManager
from edara.framework.ui.profiles import ExecutionProfile, ProfileStore
from edara.framework.ui.server import create_app
from tests.framework.test_research_api import _legacy, _schema
from tests.framework.test_research_versions import research, idea_request


def config():
    return {'mode': 'fake', 'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'},
        'authorization_scope': 'research_preparation', 'preparation': {'schema_version': 'experiment-preparation/v1',
        'max_download_bytes': 10000, 'max_storage_bytes': 20000, 'max_item_bytes': 1000}, 'budget_microusd': 1000}


def test_historical_tree_get_is_read_only_and_does_not_enroll(tmp_path):
    workspace = _legacy(tmp_path)
    path = workspace/'research.db'
    before, schema = hashlib.sha256(path.read_bytes()).hexdigest(), _schema(path)
    with TestClient(create_app([workspace])) as client:
        run = client.get('/api/runs').json()['runs'][0]['run_id']
        response = client.get('/api/runs/'+run+'/research-tree')
        assert response.status_code == 200 and response.json() == {}
    assert _schema(path) == schema
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize('change', [{'authorization_scope': 'execution'}, {'research_tree': None},
    {'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'experiment_completed'}}])
def test_invalid_dfs_authority_is_rejected_before_start_or_schema(tmp_path, change):
    value = {**config(), **change}
    with pytest.raises(FrameworkError):
        PolicyWorkerManager().start(tmp_path/'untouched', value, idempotency_key='invalid')
    assert not (tmp_path/'untouched').exists()
    with pytest.raises(ValidationError):
        ExecutionProfile.model_validate({k: v for k, v in value.items() if k != 'budget_microusd'})


def test_dfs_profile_resolves_frozen_new_protocol_and_original_budget(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path/'profiles')
    value = {k: v for k, v in config().items() if k != 'budget_microusd'}
    saved = store.save_execution('dfs', value, expected_version=None, idempotency_key='profile')
    frozen = store.resolve_execution(saved['version_id'], purpose='policy')
    assert frozen['research_tree'] == config()['research_tree']
    assert frozen['authorization_scope'] == 'research_preparation'
    assert frozen['policy_protocol'] == 'research/offers-v2'
    assert frozen['atom_evidence_limits']['max_rounds'] == 3
    launches = []
    manager = PolicyWorkerManager()
    monkeypatch.setattr(manager, '_start_thread', lambda *args: launches.append(args))
    workspace = _legacy(tmp_path/'topic')
    first = manager.start(workspace, {**frozen, 'budget_microusd': 1000}, idempotency_key='start')
    second = manager.start(workspace, {**frozen, 'budget_microusd': 1000}, idempotency_key='start')
    assert first == second and len({item[2] for item in launches}) == 1
    from edara.framework.p1a.db import Database
    from edara.framework.execution.service import RuntimeService
    db = Database(workspace/'research.db')
    try:
        runtime = RuntimeService(db.conn)
        assert runtime.budget()['limit_microusd'] == 1000
        assert runtime.get_execution(first['execution_id'])['config']['research_tree'] == config()['research_tree']
    finally:
        db.close()


def test_automatic_review_only_advances_the_active_candidate(research):
    from edara.framework.execution.context import execution_scope
    from edara.framework.policy import research_tree
    from edara.framework.policy.science import PolicyScienceService
    db, service, contract = research
    first = service.create_version(idea_request(contract))
    alternative = service.create_version(idea_request(contract, artifact='alternative', key='alternative',
        payload={**first['payload'], 'title': 'Retained unexplored alternative'}))
    with execution_scope(db, kind='tree-route-test', config=config(), budget_microusd=1000) as execution:
        science = PolicyScienceService(db.conn)
        science.initialize()
        science.configure_research_tree(config(), execution['execution_id'])
        assert research_tree.view(db.conn)['active_version_ids'] == []
        research_tree.activate(db.conn, first['version_id'], reason='Choose the first promising path', idempotency_key='choose')
        assert research_tree.view(db.conn)['active_version_ids'] == [first['version_id']]
        research_tree.check_action(db.conn, {'action': 'review_version', 'target_version': first['version_id']})
        with pytest.raises(FrameworkError) as blocked:
            research_tree.check_action(db.conn, {'action': 'review_version', 'target_version': alternative['version_id']})
        assert blocked.value.code == 'research_tree_inactive_path'
        tree = research_tree.view(db.conn)
        assert next(b for b in tree['branches'] if alternative['version_id'] in b['version_ids'])['state'] == 'unexplored'
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 0
