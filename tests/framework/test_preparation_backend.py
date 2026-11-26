import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest
from docker.errors import NotFound

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.store import digest
from edara.framework.experiments.backend import DockerBackend, DockerConfig, quote_compute, validate_experiment_config
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.ssh_transport import SSHSettings, adapter, stage
from tests.framework.test_experiment_backend import CONFIG, DockerFixture, program
from tests.framework.test_experiment_effects import db, job


POLICY = {'schema_version': 'experiment-preparation/v1', 'public_sources': True,
          'max_download_bytes': 10000000, 'max_storage_bytes': 10000000, 'max_item_bytes': 1000000}


class PreparationDocker(DockerFixture):
    def __init__(self):
        super().__init__()
        self.images = {CONFIG['image_id']: {'Id': CONFIG['image_id'], 'Os': 'linux', 'Size': 128}}
        self.pulls = self.builds = 0
        self.build_options = None
    def inspect_distribution(self, ref, **kwargs):
        return {'Descriptor': {'digest': 'sha256:' + '2' * 64}}
    def pull(self, ref, **kwargs):
        self.pulls += 1
        self.images[ref] = {'Id': CONFIG['image_id'], 'Os': 'linux', 'Size': 128, 'RepoDigests': [ref]}
        yield {'status': 'Downloading', 'id': 'layer', 'progressDetail': {'current': 64}}
        yield {'status': 'Download complete', 'id': 'layer'}
    def inspect_image(self, identity):
        if identity not in self.images:
            raise NotFound('absent')
        return copy.deepcopy(self.images[identity])
    def build(self, **kwargs):
        self.builds += 1; self.build_options = kwargs
        image = {'Id': 'sha256:' + '3' * 64, 'Os': 'linux', 'Size': 256, 'Config': {'Labels': kwargs['labels']}}
        self.images[kwargs['tag']] = image; self.images[image['Id']] = image
        yield {'stream': 'Built fixed fixture environment'}
    def info(self):
        return {'NCPU': 4, 'MemTotal': 1024**3}
    def logs(self, identity, **kwargs):
        actual = self.containers[identity]
        entry = actual['Config']['Cmd'][4]
        if entry == 'check.py':
            value = {'installation_verified': True, 'imports': []}
        elif entry == 'probe.py' and actual['HostConfig'].get('DeviceRequests'):
            value = {'gpu_devices': [{'id': 'GPU-test', 'memory_bytes': 1024**3, 'driver': 'fixture'}]}
        elif entry == 'probe.py':
            value = {'target_tags': ['py3-none-any'], 'marker_environment': {'python_version': '3.11'}, 'actual_image_id': actual['Image']}
        else:
            value = {'actual': 6}
        envelope = {'schema': 'edara-output/v1', 'exit_code': 0,
                    'files': {'result.json': base64.b64encode(json.dumps(value).encode()).decode()},
                    'resource_usage': {'elapsed_seconds': 2}}
        return iter([b'EDARA_RESULT_V1:' + base64.b64encode(json.dumps(envelope).encode()) + b'\n'])


def test_public_image_freezes_digest_and_build_runs_offline_with_real_receipts(db, tmp_path, monkeypatch):
    monkeypatch.setattr('edara.framework.experiments.resources.ResourceService._public_url', lambda *args: None)
    client = PreparationDocker(); backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        image = backend.prepare_image(parent, 'example/python:tag', max_bytes=1000000)
        assert image['pinned_reference'].endswith('@sha256:' + '2' * 64)
        assert backend.prepare_image(parent, 'example/python:tag', max_bytes=1000000) == image
        recipe = {'base_image_id': image['image_id'], 'files': {'module.py': 'VALUE=1'},
                  'commands': [['python', '-c', 'print(1)']], 'imports': [], 'input_binding': 'fixture-input'}
        result = backend.build_environment(parent, recipe, {'data.txt': base64.b64encode(b'fixed').decode()})
        assert result['installation_verified'] and result['input_binding'] == 'fixture-input'
        assert EffectService(db.conn).receipt(result['effect_id'], job_id=parent)['result'] == result
        assert client.build_options['network_mode'] == 'none' and client.build_options['pull'] is False
        assert backend.build_environment(parent, recipe, {'data.txt': base64.b64encode(b'fixed').decode()}) == result
        assert client.pulls == client.builds == client.starts == 1


def test_target_python_probe_uses_actual_target_output_and_reuses_original(db, tmp_path, monkeypatch):
    monkeypatch.setattr('edara.framework.experiments.resources.ResourceService._public_url', lambda *args: None)
    client = PreparationDocker(); backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        value = backend.probe_python(parent, 'example/python:tag')
        assert value['output']['target_tags'] == ['py3-none-any']
        assert EffectService(db.conn).receipt(value['effect_id'], job_id=parent)['result'] == value
        assert backend.probe_python(parent, 'example/python:tag') == value and client.pulls == client.starts == 1


def test_later_tool_jobs_reuse_probe_image_and_built_environment_through_original_receipts(db, tmp_path, monkeypatch):
    from edara.framework.experiments.environment import EnvironmentService
    monkeypatch.setattr('edara.framework.experiments.resources.ResourceService._public_url', lambda *args: None)
    client = PreparationDocker(); backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        first = job(db, 'probe-job')
        backend.probe_python(first, 'example/python:tag')
        recipe = {'image_reference': 'example/python:tag', 'plan_version_id': 'plan', 'imports': [], 'commands': []}
        service = EnvironmentService(db.conn, tmp_path / 'backend')
        second = job(db, 'build-job')
        environment = service.prepare_recipe(second, recipe, backend=backend)
        third = job(db, 'reuse-job')
        reused = service.prepare_recipe(third, recipe, backend=backend)
        assert reused['id'] == environment['id']
        assert client.pulls == client.builds == 1 and client.starts == 2
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_continuation'")['n'] >= 3


def test_gpu_selection_and_compute_probe_are_exact_and_preparation_cannot_experiment(db, tmp_path):
    client = PreparationDocker(); config = CONFIG | {'gpu_devices': ['GPU-test'], 'cost_per_hour_microusd': 0}
    backend = DockerBackend(db.conn, tmp_path / 'backend', config, client=client); backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        with pytest.raises(FrameworkError, match='cannot execute'):
            backend.run(parent, program())
        value = backend.probe_resources(parent)
        assert value['capabilities']['gpu_count'] == 1
        assert value['config_sha256'] == digest(validate_experiment_config(config))
        actual = next(iter(client.containers.values()))
        assert actual['HostConfig']['DeviceRequests'][0]['DeviceIDs'] == ['GPU-test']
        request = program() | {'task_kind': 'smoke', 'gpu_devices': ['GPU-other']}
        with pytest.raises(FrameworkError, match='unauthorized GPU'):
            backend.prepare(parent, request)


@pytest.mark.parametrize('failure', [None, 'authentication', 'hostkey'])
def test_explicit_ssh_credentials_and_host_key_do_not_read_ambient_config(monkeypatch, failure):
    import paramiko
    generated = paramiko.RSAKey.generate(1024)
    config = DockerConfig.model_validate(CONFIG | {'endpoint': 'ssh://runner@gpu.example:2222',
        'ssh': {'host_key': generated.get_name() + ' ' + generated.get_base64(), 'key_file_env': 'FIXTURE_SSH_KEY', 'remote_root': '/work/edara'}})
    seen = {}
    class Client:
        def __init__(self): self.keys = paramiko.HostKeys()
        def get_host_keys(self): return self.keys
        def set_missing_host_key_policy(self, policy): seen['policy'] = type(policy).__name__
        def connect(self, **kwargs):
            seen.update(kwargs)
            if failure == 'authentication': raise paramiko.AuthenticationException('fixture')
            if failure == 'hostkey': raise paramiko.BadHostKeyException('gpu.example', generated, generated)
        def close(self): pass
    monkeypatch.setattr(paramiko, 'SSHClient', Client)
    monkeypatch.setenv('FIXTURE_SSH_KEY', '/explicit/key')
    if failure:
        with pytest.raises(FrameworkError) as error:
            adapter(config)
        assert error.value.code == ('credential_unavailable' if failure == 'authentication' else 'ssh_host_key_mismatch')
        assert seen['look_for_keys'] is False and seen['allow_agent'] is False
        return
    transport = adapter(config)
    try:
        assert seen['hostname'] == 'gpu.example' and seen['port'] == 2222
        assert seen['look_for_keys'] is False and seen['allow_agent'] is False
        assert seen['key_filename'] == '/explicit/key' and seen['policy'] == 'RejectPolicy'
        assert '[gpu.example]:2222' in transport.ssh_client.keys
    finally:
        transport.close()


def test_remote_staging_only_writes_frozen_bytes_below_selected_root(tmp_path):
    class SFTP:
        def path(self, value):
            assert value.startswith('/work/') or value == '/work'
            return tmp_path / value.removeprefix('/work').lstrip('/')
        def lstat(self, value): return self.path(value).lstat()
        def mkdir(self, value, mode): self.path(value).mkdir(mode=mode)
        def open(self, value, mode): return self.path(value).open('xb' if mode == 'wx' else mode)
        def close(self): pass
    class Client:
        def open_sftp(self): return SFTP()
    settings = SSHSettings(host_key='ssh-ed25519 YWJjZA==', key_file_env='KEY', remote_root='/work')
    files = {'code/main.py': b'print(1)', 'input/data.json': b'{}'}
    assert stage(Client(), settings, 'jobs/fixed', files) == '/work/jobs/fixed'
    stage(Client(), settings, 'jobs/fixed', files, verify_only=True)
    (tmp_path / 'jobs/fixed/code/main.py').write_bytes(b'print(2)')
    with pytest.raises(FrameworkError, match='bytes differ'):
        stage(Client(), settings, 'jobs/fixed', files, verify_only=True)


def test_remote_compute_quote_requires_explicit_price_and_is_bounded():
    import paramiko
    key = paramiko.RSAKey.generate(1024)
    config = CONFIG | {'endpoint': 'ssh://runner@gpu.example', 'ssh': {'host_key': key.get_name() + ' ' + key.get_base64(),
              'key_file_env': 'KEY', 'remote_root': '/work'}}
    assert quote_compute(config)['status'] == 'unknown'
    assert quote_compute(config | {'cost_per_hour_microusd': 3600000})['cost_bound_microusd'] == 120000
    assert quote_compute(config | {'cost_per_hour_microusd': 0})['cost_bound_microusd'] == 0


def test_compute_limits_follow_explicit_resource_authority_not_old_small_host_ceiling(db, tmp_path):
    limits = {'cpus': 16, 'memory_bytes': 32 * 1024**3, 'pids': 256, 'timeout_seconds': 7200, 'output_bytes': 1024**2}
    config = validate_experiment_config(CONFIG | {'limits': limits})
    assert config['limits']['cpus'] == 16
    client = PreparationDocker(); backend = DockerBackend(db.conn, tmp_path / 'backend', config, client=client)
    backend.initialize()
    with execution_scope(db, kind='experiment'):
        parent = job(db)
        with pytest.raises(FrameworkError, match='exceeds'):
            backend.prepare(parent, program() | {'limits': limits | {'cpus': 17}})
        assert client.creates == 0


def test_pull_unknown_is_not_reissued_and_keeps_original_attempt(db, tmp_path, monkeypatch):
    monkeypatch.setattr('edara.framework.experiments.resources.ResourceService._public_url', lambda *args: None)
    client = PreparationDocker()
    def lost(ref, **kwargs):
        client.pulls += 1
        yield {'status': 'Downloading', 'id': 'layer', 'progressDetail': {'current': 8}}
        raise ConnectionError('fixture lost response')
    client.pull = lost
    backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client); backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        with pytest.raises(ConnectionError): backend.prepare_image(parent, 'example/image:tag', max_bytes=1000)
        with pytest.raises(FrameworkError) as error: backend.prepare_image(parent, 'example/image:tag', max_bytes=1000)
        assert error.value.code == 'outcome_unknown'
        assert client.pulls == 1 and db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 1


def test_completed_build_after_disconnect_is_observed_by_exact_labels_not_rebuilt(db, tmp_path):
    client = PreparationDocker()
    original = client.build
    def lost(**kwargs):
        yield from original(**kwargs)
        raise ConnectionError('fixture disconnect after daemon built image')
    client.build = lost
    backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client); backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        recipe = {'base_image_id': CONFIG['image_id'], 'commands': [], 'imports': []}
        with pytest.raises(ConnectionError): backend.build_environment(parent, recipe, {})
        client.build = lambda **kwargs: (_ for _ in ()).throw(AssertionError('Do not build twice'))
        result = backend.build_environment(parent, recipe, {})
        assert result['installation_verified'] and client.builds == 1 and client.starts == 1
        effect = EffectService(db.conn).get(result['effect_id'])
        assert len(effect['attempts']) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_transport_receipt' AND json_extract(result_json,'$.operation_id')=?", (result['effect_id'],))['n'] == 1


def test_built_environment_cannot_claim_success_when_actual_import_smoke_fails(db, tmp_path):
    client = PreparationDocker()
    def logs(identity, **kwargs):
        payload = {'schema': 'edara-output/v1', 'exit_code': 0, 'files': {}, 'resource_usage': {'elapsed_seconds': 1}}
        return iter([b'EDARA_RESULT_V1:' + base64.b64encode(json.dumps(payload).encode()) + b'\n'])
    client.logs = logs
    backend = DockerBackend(db.conn, tmp_path / 'backend', CONFIG, client=client); backend.initialize()
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': POLICY}):
        parent = job(db)
        with pytest.raises(FrameworkError) as error:
            backend.build_environment(parent, {'base_image_id': CONFIG['image_id'], 'commands': [], 'imports': []}, {})
        assert error.value.code == 'environment_smoke_failed'
