import base64
import hashlib

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.store import digest
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.environment import EnvironmentService
from edara.framework.experiments.preparation_tools import PreparationTools
from tests.framework.test_experiment_effects import db, job
from tests.framework.test_preparation_tools import policy, service, archive


class BuildBackend:
    def __init__(self, db, *, failed=False):
        self.effects = EffectService(db.conn); self.effects.initialize()
        self.requests, self.failed = [], failed

    def _effect(self, job_id, kind, request, output):
        identity = 'fixture-' + digest([kind, request])
        effect = self.effects.prepare(identity, job_id=job_id, kind=kind, request=request)
        if effect['result']:
            return self.effects.receipt(identity, job_id=job_id)['result']
        self.effects.claim(identity, job_id=job_id)
        result = {**output, 'effect_id': identity}
        self.effects.capture(identity, result)
        self.requests.append(request)
        return result

    def prepare_image(self, job_id, image_ref, *, max_bytes):
        return self._effect(job_id, 'environment_prepare', {'image_ref': image_ref, 'max_bytes': max_bytes},
                            {'status': 'succeeded', 'image_id': 'sha256:' + 'a' * 64})

    def build_environment(self, job_id, recipe, materials):
        assert recipe['base_image_id'] == 'sha256:' + 'a' * 64
        assert recipe['input_binding']
        return self._effect(job_id, 'environment_prepare', {'recipe': recipe, 'materials': materials},
            {'status': 'failed' if self.failed else 'succeeded', 'installation_verified': not self.failed,
             'image_id': 'sha256:' + 'b' * 64, 'environment_id': 'fixture-env', 'build_log': 'fixed smoke output',
             'input_binding': recipe['input_binding']})


def test_recipe_builds_frozen_source_in_backend_and_reuses_original_effects(db, monkeypatch):
    source = archive({'framework/module.py': b'value = 7\n', 'framework/pyproject.toml': b'[project]\nname="demo"\n'})
    acquisition = service(db, monkeypatch, lambda request: httpx.Response(200, content=source))
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        material = acquisition.fetch(parent, url='https://source.invalid/framework.tar.gz', purpose='Reuse fixed source framework', visibility=['worker'])
        backend = BuildBackend(db)
        recipe = {'image_reference': 'python:fixture', 'materials': [{'resource_id': material['resource_id'], 'path': 'framework', 'extract': True, 'strip_root': True}],
                  'files': {}, 'commands': [['python', '-m', 'pip', 'install', '--no-index', '--no-deps', './materials/framework']],
                  'imports': ['module']}
        environment = EnvironmentService(db.conn, db.path.parent)
        first = environment.prepare_recipe(parent, recipe, backend=backend)
        replay = environment.prepare_recipe(parent, recipe, backend=backend)
        assert replay == first and first['installation_verified']
        assert len(first['verification_effect_ids']) == 2 and len(backend.requests) == 2
        assert base64.b64decode(backend.requests[1]['materials']['framework/module.py']) == b'value = 7\n'
        assert first['material_bindings'][0]['sha256'] == hashlib.sha256(source).hexdigest()
        assert first['scientific_validity'] == 'not_assessed'


def test_failed_build_never_creates_verified_environment(db, monkeypatch):
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        backend = BuildBackend(db, failed=True)
        with pytest.raises(FrameworkError, match='has not succeeded'):
            EnvironmentService(db.conn, db.path.parent).prepare_recipe(job(db),
                {'image_reference': 'python:fixture'}, backend=backend)
        assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiment_facts'") or db.fetchone("SELECT COUNT(*) n FROM experiment_facts WHERE fact_kind='environments'")['n'] == 0
        failed = backend.effects.get(backend.effects.conn.execute("SELECT operation_id FROM execution_operations ORDER BY rowid DESC LIMIT 1").fetchone()[0])
        assert failed['result']['status'] == 'failed' and failed['raw'] is not None


def test_environment_manifest_requires_actual_receipt_not_self_report(db):
    class FalseBackend:
        def prepare_image(self, *args, **kwargs):
            return {'status': 'succeeded', 'image_id': 'sha256:' + 'a' * 64, 'effect_id': 'invented'}
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        with pytest.raises(FrameworkError, match='invented'):
            EnvironmentService(db.conn, db.path.parent).prepare_recipe(job(db), {'image_reference': 'python:fixture'}, backend=FalseBackend())


def test_target_tags_must_come_from_original_probe_receipt(db):
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        with pytest.raises(FrameworkError, match='invented'):
            PreparationTools(db).execute(job(db), 'resolve_dependencies', {'requirements': ['demo'], 'target_probe_effect_id': 'invented'})


def test_following_step_consumes_original_system_probe_without_a_second_attempt(db):
    from edara.framework.experiments.preparation_backend import PYTHON_PROBE_SCRIPT
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        effects = EffectService(db.conn); effects.initialize()
        effects.prepare('python-probe', job_id=job(db), kind='docker', request={'program': {
            'node_id': 'python-target', 'task_kind': 'environment', 'image_id': 'sha256:' + 'a' * 64,
            'files': {'probe.py': PYTHON_PROBE_SCRIPT}, 'entrypoint': 'probe.py'}})
        effects.claim('python-probe'); effects.capture('python-probe', {'status': 'succeeded', 'output': {
            'target_tags': ['py3-none-any'], 'marker_environment': {'python_version': '3.11'}, 'actual_image_id': 'sha256:' + 'a' * 64}})
        proof = PreparationTools(db)._receipt(job(db, 'next-step'), 'python-probe', python_probe=True)
        assert proof['result']['status'] == 'succeeded'
        assert len(effects.get('python-probe')['attempts']) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_continuation' AND json_extract(result_json,'$.operation_id')='python-probe'")['n'] == 1


def test_production_tools_resolve_backend_per_job_and_close_it_lazily(db, monkeypatch):
    from edara.framework.experiments.bindings import effective_config as original_config
    opened, closed = [], []
    selected = {'endpoint': 'unix:///first.sock'}
    def config(conn, *, job_id=None, execution_id=None):
        return original_config(conn, job_id=job_id, execution_id=execution_id) | {'mode': 'live', 'experiment': dict(selected)}
    monkeypatch.setattr('edara.framework.experiments.bindings.effective_config', config)
    class TargetBackend:
        def __init__(self, conn, root, value):
            self.conn, self.endpoint = conn, value['endpoint']; opened.append(self.endpoint)
        def probe_python(self, job_id, image_reference):
            effects = EffectService(self.conn); effects.initialize()
            identity = 'probe-' + digest([job_id, self.endpoint])
            effects.prepare(identity, job_id=job_id, kind='environment_probe', request={'endpoint': self.endpoint})
            effects.claim(identity, job_id=job_id)
            result = {'effect_id': identity, 'status': 'succeeded', 'output': {'target_tags': ['py3-none-any']}}
            effects.capture(identity, result)
            return result
        def close(self):
            closed.append(self.endpoint)
    monkeypatch.setattr('edara.framework.experiments.backend.DockerBackend', TargetBackend)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        tools = PreparationTools(db)
        first = job(db)
        # Non-compute actions do not construct a backend even with missing data.
        with pytest.raises(FrameworkError, match='missing'):
            tools.execute(first, 'inspect', {'resource_id': 'missing'})
        assert opened == []
        tools.execute(first, 'probe_environment', {'image_reference': 'python:fixture'})
        selected['endpoint'] = 'ssh://user@second.invalid'
        tools.execute(job(db, 'next-job'), 'probe_environment', {'image_reference': 'python:fixture'})
        assert opened == closed == ['unix:///first.sock', 'ssh://user@second.invalid']


def test_live_preparation_does_not_accept_an_injected_backend(db):
    with execution_scope(db, kind='prepare', config={'mode': 'live', 'preparation': policy()}, budget_microusd=0):
        with pytest.raises(FrameworkError, match='fixture-only'):
            PreparationTools(db, backend=object()).execute(job(db), 'probe_environment', {'image_reference': 'python:fixture'})


@pytest.mark.parametrize('output', [None, []])
def test_failed_python_probe_is_typed_failure_and_preserves_raw(db, output):
    from edara.framework.experiments.preparation_backend import PYTHON_PROBE_SCRIPT
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        effects = EffectService(db.conn); effects.initialize()
        parent = job(db)
        effects.prepare('failed-probe', job_id=parent, kind='docker', request={'program': {
            'node_id': 'python-target', 'task_kind': 'environment', 'image_id': 'sha256:' + 'a' * 64,
            'files': {'probe.py': PYTHON_PROBE_SCRIPT}, 'entrypoint': 'probe.py'}})
        effects.claim('failed-probe'); effects.capture('failed-probe', {'status': 'failed', 'output': output})
        original = effects.get('failed-probe')['raw']
        with pytest.raises(FrameworkError) as error:
            PreparationTools(db).execute(parent, 'resolve_dependencies', {'requirements': ['demo'], 'target_probe_effect_id': 'failed-probe'})
        assert error.value.code == 'environment_target_required'
        assert effects.get('failed-probe')['raw'] == original and len(effects.get('failed-probe')['attempts']) == 1
