"""Research-plan authority cannot acquire preparation or subject side effects."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.acquisition import AcquisitionService
from edara.framework.experiments.backend import DockerBackend
from edara.framework.experiments.bridge import APIBridge
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.environment import EnvironmentService
from edara.framework.experiments.resources import ResourceService
from edara.framework.experiments.responsibility import deny_plan_execution
from edara.framework.experiments.service import ExperimentService
from edara.framework.p1a.db import now
from edara.framework.policy.runtime import freeze_runtime_config
from edara.framework.ui.policy_worker import research_role_requirements, validate_research_preparation
from edara.framework.ui.profiles import ExecutionProfile, ProfileStore
from tests.framework.test_experiment_backend import CONFIG, program
from tests.framework.test_experiment_bridge import protocol
from tests.framework.test_experiment_effects import db
from tests.framework.test_preparation_backend import POLICY
from tests.framework.test_workbench_profiles import _model


def config(**extra):
    return {'mode': 'fake', 'authorization_scope': 'research_plan',
            'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'}, **extra}


def planning_job(db):
    identity = 'plan-authority-check'
    db.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)',
               (identity, 'research', 'research_plan_check', 'research', 'running', '{}', now()))
    db.conn.commit()
    return identity


class NoExternalCalls:
    def __getattr__(self, name):
        def denied(*args, **kwargs):
            pytest.fail('Plan-only operation reached external dependency: ' + name)
        return denied


def test_plan_profile_freezes_without_preparation_or_execution_permissions(tmp_path):
    store = ProfileStore(tmp_path / 'profiles')
    model = _model(store)['version_id']
    payload = config(roles={'implementation_model_config': model}, experiment_model_profiles=[model],
        experiment_node_bindings={'plan_version_id': 'prospective-plan',
            'nodes': {'subject': {'profile_version': model, 'max_calls': 8}}})
    profile = ExecutionProfile.model_validate(payload)
    assert profile.preparation is None and profile.experiment is None
    saved = store.save_execution('plans', payload, expected_version=None, idempotency_key='plan-profile')
    frozen = store.resolve_execution(saved['version_id'])
    assert frozen['research_tree']['completion_target'] == 'plan_reviewed'
    assert not frozen.get('preparation') and not frozen.get('experiment')
    assert model in frozen['experiment_model_profiles']
    assert frozen['experiment_node_bindings'] == payload['experiment_node_bindings']
    assert freeze_runtime_config(frozen) == frozen
    validation = store.validate_execution(payload)
    assert validation['ready']
    for purpose in ('preparation', 'implementation', 'implementation_verifier', 'experiment',
                    'result_assessment', 'study_synthesis'):
        assert not validation['purposes'][purpose]['ready']
        assert validation['purposes'][purpose]['scope_error'] == 'research_plan_only'
        with pytest.raises(FrameworkError) as failure:
            store.resolve_execution(saved['version_id'], purpose)
        assert failure.value.code == 'research_plan_only'


@pytest.mark.parametrize('extra', [
    {'preparation': POLICY}, {'experiment': CONFIG},
    {'resource_grants': [{'kind': 'local', 'path': '/tmp/data', 'sha256': '1' * 64,
                          'visibility': ['executor'], 'max_bytes': 1024}]},
    {'preparation_resources': ['resource-fixture']},
])
def test_plan_profile_cannot_hide_preparation_authority(extra):
    with pytest.raises((ValidationError, FrameworkError)):
        ExecutionProfile.model_validate(config(**extra))


def test_frozen_plan_cannot_smuggle_backend_alias():
    with pytest.raises(FrameworkError):
        freeze_runtime_config(config(experiment_config=CONFIG))
    with pytest.raises(FrameworkError):
        freeze_runtime_config(config(runtime_config_schema='execution-config/v1', experiment_config=CONFIG))


def test_live_plan_start_requires_research_and_three_reviewers_but_no_implementation(tmp_path, monkeypatch):
    monkeypatch.setenv('EDARA_PROFILE_TEST_CREDENTIAL', 'fixture-only')
    store = ProfileStore(tmp_path / 'profiles')
    model = _model(store)['version_id']
    assert set(research_role_requirements('research_plan')) == {'fast_extract', 'author_reasoning', 'review_panel'}
    roles = {role: model for role in research_role_requirements('research_plan') if role != 'review_panel'}
    roles['review_panel'] = [model] * 3
    payload = config(mode='live', roles=roles)
    assert store.validate_execution(payload)['ready']
    saved = store.save_execution('plan-live', payload, expected_version=None, idempotency_key='plan-live')
    frozen = store.resolve_execution(saved['version_id'])
    validate_research_preparation(frozen)
    assert all(frozen.get(role) for role in ('fast_extract', 'author_reasoning', 'review_panel',
                                             'fast_extract_model_config', 'author_model_config', 'review_model_configs'))
    assert all(not frozen.get(role) for role in ('implementation_model_config', 'reference_analyst_model_config',
                                               'implementation_verifier_model_config', 'experiment', 'preparation'))
    insufficient = deepcopy(payload); insufficient['roles']['review_panel'] = [model]
    assert 'reviewer_slots:3' in store.validate_execution(insufficient)['missing_roles']
    for role in ('fast_extract', 'author_reasoning'):
        omitted = deepcopy(payload); omitted['roles'].pop(role)
        assert role in store.validate_execution(omitted)['missing_roles']
    with pytest.raises(FrameworkError) as failure:
        validate_research_preparation({**frozen, 'review_panel': frozen['review_panel'][:1]})
    assert failure.value.code == 'review_config_required'
    canonical_live = {
        k: frozen[k]
        for k in ('mode', 'authorization_scope', 'research_tree', *research_role_requirements('research_plan'))
    }
    validate_research_preparation(canonical_live)
    for role in research_role_requirements('research_plan'):
        missing = dict(canonical_live); missing.pop(role)
        with pytest.raises(FrameworkError):validate_research_preparation(missing)


def test_preparation_profile_retains_original_responsibility_policy():
    legacy = {'mode': 'fake', 'authorization_scope': 'research_preparation',
              'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'},
              'preparation': POLICY}
    validate_research_preparation(legacy)
    frozen = freeze_runtime_config(legacy)
    assert frozen['preparation']['responsibility_policy'] == 'system-preparation/v1'
    assert frozen['research_tree'] == legacy['research_tree']
    assert ExecutionProfile.model_validate(legacy).preparation['schema_version'] == 'experiment-preparation/v1'


@pytest.mark.parametrize('operation', [
    'effect_prepare', 'effect_claim', 'effect_intent', 'resource_import', 'resource_download', 'resource_revoke',
    'acquire', 'environment', 'image', 'environment_build', 'probe_python', 'probe_resources',
    'docker_prepare', 'docker_probe', 'docker_start', 'docker_collect',
    'authorize', 'implement', 'verify', 'execute', 'analyze', 'service_model', 'plan_check',
    'subject', 'subject_exchange',
])
def test_plan_authority_denies_direct_side_effects_before_network_artifacts_and_holds(db, tmp_path, operation):
    storage = tmp_path / 'never-created'
    external = NoExternalCalls()
    service = ExperimentService(db.conn, storage)
    backend = DockerBackend(db.conn, storage, CONFIG, client=external)
    resources = ResourceService(db.conn, storage, transport=external)
    acquire = AcquisitionService(db.conn, storage, transport=external)
    bridge = APIBridge(db, protocol(), client_factory=lambda *args: pytest.fail('Subject client constructed'))
    effects = EffectService(db.conn)
    with execution_scope(db, kind='policy', budget_microusd=1000, config=config()):
        identity = planning_job(db)
        request = {'job_id': identity, 'idempotency_key': 'forbidden-command'}
        before_budget = RuntimeService(db.conn).budget()
        before_changes = db.conn.total_changes
        operations = {
            'effect_prepare': lambda: effects.prepare('effect', job_id=identity, kind='docker', request={}, quote_microusd=10),
            'effect_claim': lambda: effects.claim('effect', job_id=identity),
            'effect_intent': lambda: effects.intent('effect', 'start', job_id=identity),
            'resource_import': lambda: resources.import_local(identity, path=tmp_path / 'missing', expected_sha256='1' * 64),
            'resource_download': lambda: resources.download(identity, url='https://fixture.invalid/data', expected_sha256='1' * 64, max_bytes=10),
            'resource_revoke': lambda: resources.revoke('resource', job_id=identity, reason='Fixture revocation'),
            'acquire': lambda: acquire.fetch(identity, url='https://fixture.invalid/data', purpose='Fixture acquisition'),
            'environment': lambda: EnvironmentService(db.conn, storage).prepare(identity, {}),
            'image': lambda: backend.prepare_image(identity, 'fixture:latest', max_bytes=1000),
            'environment_build': lambda: backend.build_environment(identity, {'base_image_id': CONFIG['image_id']}, {}),
            'probe_python': lambda: backend.probe_python(identity, 'fixture:latest'),
            'probe_resources': lambda: backend.probe_resources(identity),
            'docker_prepare': lambda: backend.prepare(identity, program()),
            'docker_probe': lambda: backend.probe(),
            'docker_start': lambda: backend.start(identity, 'effect'),
            'docker_collect': lambda: backend.collect('effect'),
            'authorize': lambda: service.authorize(request),
            'implement': lambda: service.implement(request, external),
            'verify': lambda: service.verify_implementation(request, external),
            'execute': lambda: service.execute(request, backend),
            'analyze': lambda: service.analyze(request, backend),
            'service_model': lambda: service._model(request, 'implementation', external, {}),
            'plan_check': lambda: service._check_plan('plan'),
            'subject': lambda: bridge.invoke('a', job_id=identity),
            'subject_exchange': lambda: bridge.exchange(external, 'effect', job_id=identity),
        }
        with pytest.raises(FrameworkError) as failure:operations[operation]()
        assert failure.value.code == 'research_plan_only'
        assert db.conn.total_changes == before_changes
        assert RuntimeService(db.conn).budget() == before_budget
        assert not storage.exists()


def test_plan_guard_uses_frozen_owner_even_if_an_effective_config_claims_execution(db):
    with execution_scope(db, kind='policy', config=config()):
        with pytest.raises(FrameworkError) as failure:
            deny_plan_execution(db.conn, config={'authorization_scope': 'execution'})
        assert failure.value.code == 'research_plan_only'


def test_runtime_does_not_construct_implementation_clients_for_plan_metadata(monkeypatch, tmp_path):
    from edara.framework.policy import runtime
    from tests.framework.test_p1a_live_ledger import _profile
    profile = _profile().model_dump(mode='json')
    made = []
    class Client:
        def __init__(self, db, profile, *, budget_microusd, phase):made.append(phase)
    monkeypatch.setattr(runtime, 'LiveModelClient', Client)
    monkeypatch.setattr(runtime, 'Dispatcher', lambda *args, **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(runtime, 'TopicPlanner', lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, 'CoverageJudge', lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, '_p2_clients', lambda *args: {})
    monkeypatch.setattr(runtime, '_search', lambda *args, **kwargs: None)
    value = {
        'mode': 'live',
        'authorization_scope': 'research_plan',
        'engine': 'tree',
        'research_tree': {'protocol': 'tree-pipeline/v2', 'completion_target': 'plan_reviewed'},
        'experiment_plan_model_config': profile,
        'implementation_model_config': profile,
        'reference_analyst_model_config': profile,
        'implementation_verifier_model_config': profile,
    }
    result = runtime.build(tmp_path, value)
    try:
        assert set(result.dispatcher.experiment_clients) == {'experiment_plan'}
        assert made.count('experiment') == 1
    finally:
        result.memory.close()
    engine = runtime.build_tree_engine(tmp_path, value)
    try:
        assert made.count('experiment') == 1
    finally:
        if engine._owns_db:
            engine.db.close()


@pytest.mark.parametrize('key', ['preparation', 'experiment', 'experiment_config', 'resource_grants',
                                'preparation_resources', 'preparation_sources'])
def test_runtime_plan_scope_rejects_execution_authority_before_resolving_inputs(key):
    with pytest.raises(FrameworkError) as failure:
        freeze_runtime_config(config(**{key: {'unresolved': 'must not be opened'}}))
    assert failure.value.code == 'research_plan_authorization_invalid'


@pytest.mark.parametrize('action', ['implement', 'docker_start', 'docker_cancel'])
def test_frozen_job_keeps_plan_authority_outside_its_original_context(db, tmp_path, action):
    with execution_scope(db, kind='policy', config=config()) as execution:
        identity = planning_job(db)
        RuntimeService(db.conn).bind_job(identity, execution['execution_id'])
    before = db.conn.total_changes
    backend = DockerBackend(db.conn, tmp_path / 'absent', CONFIG, client=NoExternalCalls())
    operations = {
        'implement': lambda: ExperimentService(db.conn, tmp_path / 'absent').implement({'job_id': identity}, NoExternalCalls()),
        'docker_start': lambda: backend.start(identity, 'old-effect'),
        'docker_cancel': lambda: backend.cancel(identity, 'old-effect'),
    }
    with pytest.raises(FrameworkError) as failure:
        operations[action]()
    assert failure.value.code == 'research_plan_only'
    assert db.conn.total_changes == before
