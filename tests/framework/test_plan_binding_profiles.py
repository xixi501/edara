from copy import deepcopy

import pytest

from edara.framework.ui.profiles import ExecutionProfile, ProfileStore
from edara.framework.experiments.service import ExperimentService
from tests.framework.test_workbench_profiles import _model
from tests.framework.test_experiment_api import experiment_api
from tests.framework.test_research_versions import research


def test_plan_node_bindings_resolve_only_selected_immutable_profiles(tmp_path):
    store = ProfileStore(tmp_path / 'profiles')
    profile = _model(store)
    identity = profile['version_id']
    payload = {'mode': 'fake', 'experiment_model_profiles': [identity],
        'experiment_node_bindings': {'plan_version_id': 'plan-exact',
            'nodes': {'subject': {'profile_version': identity, 'max_calls': 8}}}}
    before = deepcopy(payload)
    saved = store.save_execution('bound-plan', payload, expected_version=None, idempotency_key='bound-plan')
    config = store.resolve_execution(saved['version_id'], 'experiment')
    assert config['experiment_node_bindings'] == payload['experiment_node_bindings']
    assert identity in config['experiment_model_profiles']
    assert payload == before
    for changed in ({**payload, 'experiment_model_profiles': []},
            {**payload, 'experiment_node_bindings': {'plan_version_id': 'plan-exact',
                'nodes': {'subject': {'profile_version': identity, 'max_calls': 0}}}}):
        with pytest.raises(ValueError):
            ExecutionProfile.model_validate(changed)
    assert 'experiment_node_bindings' not in ExecutionProfile(mode='fake').model_dump(mode='json')


def test_http_preview_uses_selected_frozen_binding_config_without_writes(experiment_api, monkeypatch):
    env = experiment_api
    captured = []
    config = {'mode': 'fake', 'experiment_node_bindings': {'plan_version_id': env['plan']['version_id'], 'nodes': {}}}
    app = env['client'].app
    monkeypatch.setattr(app.state.profile_store, 'resolve_execution', lambda identity, purpose: (
        captured.append((identity, purpose)) or deepcopy(config)))
    monkeypatch.setattr(ExperimentService, 'preview', lambda self, request, *, execution_config=None: {
        'can_execute': False, 'seen_config': execution_config, 'request': request})
    db_path = env['db'].path
    before = db_path.read_bytes()
    response = env['client'].post(f"/api/runs/{env['run']}/experiment-previews", json={
        'plan_version_id': env['plan']['version_id'], 'expected_plan_head': env['plan']['version_id'],
        'expected_topic_contract_version': env['plan']['topic_contract_version'],
        'execution_profile_version': 'execution-profile-explicit'})
    assert response.status_code == 200, response.text
    assert captured == [('execution-profile-explicit', 'experiment')]
    assert response.json()['seen_config'] == config
    assert db_path.read_bytes() == before
