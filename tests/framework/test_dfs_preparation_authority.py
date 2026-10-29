"""Preparation scope tests use the actual DFS journal and fixed local providers."""
from copy import deepcopy

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.acquisition import AcquisitionService, preparation_policy
from edara.framework.experiments.backend import DockerBackend
from edara.framework.experiments.bridge import APIBridge
from edara.framework.experiments.responsibility import POLICY, enabled, preparation_authorized
from edara.framework.experiments.resources import ResourceService
from edara.framework.policy import research_tree
from edara.framework.policy.science import PolicyScienceService
from tests.framework.experiment_fixture import JSONClient, make_version
from tests.framework.test_experiment_backend import CONFIG, DockerFixture, program
from tests.framework.test_experiment_bridge import protocol
from tests.framework.test_experiment_effects import job
from tests.framework.test_preparation_loop import prepare_authority, config
from tests.framework.test_research_versions import research, approve


def dfs_config():
    result = config()
    result.update(authorization_scope='research_preparation',
                  research_tree={'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'})
    result['preparation']['responsibility_policy'] = POLICY
    return result


def activate_plan(db, science, cfg, execution_id, plan):
    science.configure_research_tree(cfg, execution_id)
    state = research_tree.view(db.conn)
    root = next(branch for branch in state['branches'] if branch['kind'] == 'idea')
    research_tree.activate(db.conn, root['branch_id'], reason='Choose the qualified fixture path', idempotency_key='fixture-path')
    science.advance_research_tree()
    assert plan['version_id'] in research_tree.view(db.conn)['active_version_ids']
    return science.mandate()


def test_dfs_qualified_plan_enables_preparation_roles_without_rewriting_authority_or_science(research):
    db, svc, _ = research
    experiments, plan, _ = prepare_authority(research)
    original_plan = deepcopy(svc.get_version(plan['version_id']))
    cfg = dfs_config()
    science = PolicyScienceService(db.conn)
    client = JSONClient(db, lambda packet: {
        'action': 'needs_design', 'reason': 'The system designer must supply a precise stopping rule',
        'design_task': {'question': 'Specify a prospective precision rule', 'required_outputs': ['A justified design rule']}})
    with execution_scope(db, kind='dfs-preparation-fixture', config=cfg, budget_microusd=100000) as execution:
        mandate = activate_plan(db, science, cfg, execution['execution_id'], plan)
        assert mandate['preparation_plan_version_id'] == plan['version_id']
        assert mandate['mandate_version'] != plan['payload']['mandate_version']
        assert enabled(db.conn) and preparation_authorized(db.conn, cfg, plan_version_id=plan['version_id'])
        identity = job(db, 'prepare-delegation')
        with job_scope(db, identity):
            result = experiments.implement({'job_id': identity, 'plan_version_id': plan['version_id'],
                'mandate_version': mandate['mandate_version'], 'idempotency_key': 'prepare-system-design'}, client)
        assert result['status'] == 'needs_design'
        assert client.requests[0]['responsibility_policy'] == POLICY
        assert client.requests[0]['task_runtime'] == 'preparation-task/v2'
        assert 'subject_execution' in client.requests[0]['phase']['release_only']
        assert RuntimeService(db.conn).budget('run:' + execution['execution_id'])['limit_microusd'] == 100000
        assert 'execute_experiment' not in science.mandate()['allowed_actions']
    assert svc.get_version(plan['version_id']) == original_plan
    assert len(client.requests) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='experiment_subject'")['n'] == 0


def test_dfs_preparation_rejects_other_eligible_plan_and_wrong_mandate_before_model_call(research):
    db, svc, contract = research
    experiments, plan, _ = prepare_authority(research)
    cfg = dfs_config()
    science = PolicyScienceService(db.conn)
    client = JSONClient(db, {})
    with execution_scope(db, kind='dfs-preparation-fixture', config=cfg, budget_microusd=100000) as execution:
        mandate = activate_plan(db, science, cfg, execution['execution_id'], plan)
        other = make_version(svc, contract, 'experiment_plan',
            {**plan['payload'], 'mandate_version': mandate['mandate_version'], 'objective': 'Another prospective measurement'},
            [plan['payload']['proposal_version_id']], artifact='other-plan')
        approve(db, svc, other)
        research_tree.sync(db.conn)
        assert svc.eligibility(other['version_id'])['qualification'] == 'eligible'
        assert not preparation_authorized(db.conn, cfg, plan_version_id=other['version_id'])
        assert not preparation_authorized(db.conn, cfg, plan_version_id=plan['version_id'], mandate_version='wrong-mandate')
        identity = job(db, 'wrong-plan-delegation')
        with job_scope(db, identity), pytest.raises(FrameworkError, match='exact authorized'):
            experiments.implement({'job_id': identity, 'plan_version_id': other['version_id'],
                'mandate_version': mandate['mandate_version'], 'idempotency_key': 'wrong-plan'}, client)
    assert client.requests == []


@pytest.mark.parametrize('changes', [
    {'authorization_scope': 'research'},
    {'research_tree': None},
    {'research_tree': {'protocol': 'priority-dfs/v0', 'completion_target': 'preparation_ready'}},
    {'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'execute_experiment'}},
    {'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready', 'extra_authority': True}},
])
def test_invalid_research_preparation_config_cannot_enable_preparation(research, changes):
    db, _, _ = research
    experiments, plan, mandate = prepare_authority(research)
    cfg = dfs_config()
    cfg.update(changes)
    with execution_scope(db, kind='wrong-scope-fixture', config=cfg, budget_microusd=100000):
        assert not enabled(db.conn) and not preparation_authorized(db.conn, cfg)
        identity = job(db, 'invalid-scope')
        with pytest.raises(FrameworkError) as invalid:
            experiments.implement({'job_id': identity, 'plan_version_id': plan['version_id'],
                'mandate_version': mandate['mandate_version'], 'idempotency_key': 'bad-scope'}, JSONClient(db, {}))
        assert invalid.value.code in {'preparation_scope_required', 'runtime_tree_uninitialized'}


def test_dfs_unbound_plan_cannot_acquire_resources_or_invoke_subjects(research, tmp_path, monkeypatch):
    db, _, _ = research
    prepare_authority(research)
    cfg = dfs_config()
    sends = []
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    acquisition = AcquisitionService(db.conn, tmp_path / 'assets', transport=httpx.MockTransport(
        lambda request: (sends.append(request) or httpx.Response(200, content=b'fixed source'))))
    docker = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=docker)
    backend.initialize()
    with execution_scope(db, kind='unbound-scope-fixture', config=cfg, budget_microusd=100000) as execution:
        PolicyScienceService(db.conn).configure_research_tree(cfg, execution['execution_id'])
        identity = job(db, 'unbound-plan')
        with pytest.raises(FrameworkError, match='active reviewed Plan'):
            preparation_policy(db.conn, identity)
        with pytest.raises(FrameworkError, match='active reviewed Plan'):
            acquisition.fetch(identity, url='https://fixture.invalid/data', purpose='Acquire prospective material')
        with pytest.raises(FrameworkError) as subject:
            APIBridge(db, protocol(), client_factory=lambda *args: pytest.fail('Subject client must not be created')).invoke(
                'a', job_id=identity, unit_id='u1', condition='c1')
        assert subject.value.code == 'experiment_not_authorized'
        for task in ('experiment', 'analysis'):
            with pytest.raises(FrameworkError) as formal:
                backend.prepare(identity, {**program(), 'task_kind': task})
            assert formal.value.code == 'experiment_not_authorized'
    assert sends == [] and docker.creates == docker.starts == 0


def test_dfs_bound_preparation_allows_fixed_acquisition_but_never_subject_or_analysis(research, tmp_path, monkeypatch):
    db, _, _ = research
    experiments, plan, _ = prepare_authority(research)
    cfg = dfs_config()
    science = PolicyScienceService(db.conn)
    sends = []
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    acquisition = AcquisitionService(db.conn, tmp_path / 'assets', transport=httpx.MockTransport(
        lambda request: (sends.append(str(request.url)) or httpx.Response(200, content=b'fixed source'))))
    docker = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=docker)
    backend.initialize()
    with execution_scope(db, kind='dfs-preparation-fixture', config=cfg, budget_microusd=100000) as execution:
        mandate = activate_plan(db, science, cfg, execution['execution_id'], plan)
        identity = job(db, 'bound-plan')
        first = acquisition.fetch(identity, url='https://fixture.invalid/data', purpose='Acquire prospective material')
        assert acquisition.fetch(identity, url='https://fixture.invalid/data', purpose='Acquire prospective material') == first
        with pytest.raises(FrameworkError, match='does not include'):
            experiments._check_plan(plan['version_id'], mandate['mandate_version'])
        with pytest.raises(FrameworkError, match='subjects'):
            APIBridge(db, protocol(), client_factory=lambda *args: pytest.fail('Subject client must not be created')).invoke(
                'a', job_id=identity, unit_id='u1', condition='c1')
        with pytest.raises(FrameworkError, match='empirical analysis'):
            backend.prepare(identity, {**program(), 'task_kind': 'analysis'})
    assert len(sends) == 1 and docker.creates == docker.starts == 0


def test_first_ready_snapshot_allows_exact_gate_replay_but_no_new_preparation_dispatch(research, monkeypatch):
    """A fixed terminal projection exercises authority, without claiming a real ready run."""
    db, _, _ = research
    experiments, plan, _ = prepare_authority(research)
    cfg = dfs_config()
    science = PolicyScienceService(db.conn)
    with execution_scope(db, kind='dfs-preparation-fixture', config=cfg, budget_microusd=100000) as execution:
        mandate = activate_plan(db, science, cfg, execution['execution_id'], plan)
        terminal = {**research_tree.view(db.conn), 'status': 'preparation_ready', 'final_version_id': plan['version_id']}
        monkeypatch.setattr(research_tree, 'view', lambda conn: deepcopy(terminal))
        assert not preparation_authorized(db.conn, cfg, plan_version_id=plan['version_id'])
        assert preparation_authorized(db.conn, cfg, plan_version_id=plan['version_id'], readiness_replay=True)
        assert experiments._check_plan(plan['version_id'], mandate['mandate_version'],
            action='implement_experiment', readiness_replay=True)['version_id'] == plan['version_id']
        with pytest.raises(FrameworkError, match='exact active reviewed Plan'):
            experiments._check_plan(plan['version_id'], mandate['mandate_version'], action='implement_experiment')
        identity = job(db, 'completed-path-tool')
        with pytest.raises(FrameworkError, match='active reviewed Plan'):
            preparation_policy(db.conn, identity)
        terminal['final_version_id'] = 'different-plan'
        assert not preparation_authorized(db.conn, cfg, plan_version_id=plan['version_id'], readiness_replay=True)
