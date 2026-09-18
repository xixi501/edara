import json
from pathlib import Path
import subprocess

import pytest

from edara.agent.container_execution import DockerExperimentExecutor, ExecutorUnavailable, file_manifest
from edara.agent.store_v2 import StateStoreError


class Docker:
    def __init__(self, outputs, *, timeout=False, crash_after_create=False):
        self.outputs = outputs
        self.container = None
        self.calls = []
        self.timeout = timeout
        self.crash_after_create = crash_after_create

    def __call__(self, command, **kwargs):
        args = command[3:]
        self.calls.append(args)
        action = args[1]
        stdout, stderr, code = b'', b'', 0
        if action == 'inspect':
            if self.container is None:
                code, stderr = 1, b'Error: No such container'
            else:
                stdout = json.dumps([self.container]).encode()
        elif action == 'create':
            self.container = dict(Id='c' * 64, Name='/' + args[args.index('--name') + 1],
                Config={'Labels': {'edara.operation': args[args.index('--label') + 1].split('=', 1)[1]}},
                State=dict(Status='created', Running=False, ExitCode=0, OOMKilled=False))
            if self.crash_after_create:
                self.crash_after_create = False
                raise RuntimeError('parent lost before saving container ID')
        elif action == 'start':
            self.container['State'].update(Status='running', Running=True)
        elif action == 'wait':
            if self.timeout:
                raise subprocess.TimeoutExpired(command, 1)
            self.outputs.mkdir(exist_ok=True)
            (self.outputs / 'raw.csv').write_bytes(b'sample,value\n1,0.2\n')
            self.container['State'].update(Status='exited', Running=False)
        elif action == 'stop':
            self.container['State'].update(Status='exited', Running=False, ExitCode=143)
        elif action == 'logs':
            stdout, stderr = b'actual experiment log\n', b'warning\n'
        elif action == 'rm':
            self.container = None
        else:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command, code, stdout, stderr)


def setup(tmp_path, **options):
    source, inputs, operation = [tmp_path / p for p in ('code', 'inputs', 'operation')]
    source.mkdir()
    inputs.mkdir()
    (source / 'analyze.py').write_text('print("analysis")')
    docker = Docker(operation / 'outputs', **options)
    executor = DockerExperimentExecutor(executable=Path('docker'), context='desktop-linux',
        image='sha256:' + 'a' * 64, cpus=2, memory_bytes=1024**3, pids_limit=64,
        timeout_seconds=5, run_command=docker)
    args = dict(operation_directory=operation, operation_id='test-operation',
        source_directory=source, source_files=file_manifest(source), input_directory=inputs,
        entrypoint='analyze.py', arguments=['--input', '/inputs/manifest.json', '--output', '/outputs/result.json'],
        kind='formal', card_sha256='b' * 64)
    return executor, docker, args


def test_container_outputs_are_separate_and_preserved(tmp_path):
    executor, docker, args = setup(tmp_path)
    record = executor.execute(**args)
    create = next(c for c in docker.calls if c[1] == 'create')
    for value in ('--read-only', '--network', '--cap-drop', '--user', '--pids-limit'):
        assert value in create
    assert create[create.index('--network') + 1] == 'none'
    assert create[-6:] == ['-I', '/code/analyze.py', '--input', '/inputs/manifest.json', '--output', '/outputs/result.json']
    assert all('/var/run/docker.sock' not in a for a in create)
    assert record['state'] == 'removed'
    assert record['result']['source_unchanged']
    assert record['result']['output_files'][0]['path'] == 'raw.csv'
    assert (args['operation_directory'] / 'outputs/raw.csv').read_bytes().endswith(b'1,0.2\n')
    assert executor.execute(**args) == record
    assert sum(c[1] == 'start' for c in docker.calls) == 1


def test_container_create_crash_recovers_original_identity(tmp_path):
    executor, docker, args = setup(tmp_path, crash_after_create=True)
    with pytest.raises(RuntimeError, match='parent lost'):
        executor.execute(**args)
    record = executor.execute(**args)
    assert record['container_id'] == 'c' * 64
    assert sum(c[1] == 'create' for c in docker.calls) == 1
    assert sum(c[1] == 'start' for c in docker.calls) == 1


def test_timeout_stops_container_before_collection(tmp_path):
    executor, docker, args = setup(tmp_path, timeout=True)
    record = executor.execute(**args)
    assert record['stop_reason'] == 'timed_out'
    assert record['result']['exit_code'] == 143
    actions = [c[1] for c in docker.calls]
    assert actions.index('stop') < actions.index('logs') < actions.index('rm')


def test_docker_daemon_failure_is_resumable_resource_condition(tmp_path):
    executor, _docker, args = setup(tmp_path)

    def unavailable(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, b'',
            b'permission denied while trying to connect to the Docker API at npipe:////./pipe/docker_engine')

    executor.run_command = unavailable
    with pytest.raises(ExecutorUnavailable, match='Docker daemon is unavailable'):
        executor.execute(**args)


@pytest.mark.parametrize('entrypoint', ['../escape.py', '/tmp/x.py', 'C:/x.py', '-c', 'a\\b.py'])
def test_model_cannot_supply_host_path_or_interpreter_flag(tmp_path, entrypoint):
    executor, docker, args = setup(tmp_path)
    with pytest.raises(StateStoreError):
        executor.execute(**{**args, 'entrypoint': entrypoint})
    assert not docker.calls


def test_restore_running_container_does_not_repeat_execution(tmp_path):
    executor, docker, args = setup(tmp_path, crash_after_create=True)
    with pytest.raises(RuntimeError):
        executor.execute(**args)
    journal = args['operation_directory'] / 'operation.json'
    record = json.loads(journal.read_bytes())
    record.update(state='running', container_id=docker.container['Id'])
    journal.write_text(json.dumps(record))
    docker.container['State'].update(Status='running', Running=True)
    assert executor.execute(**args)['state'] == 'running'
    assert not any(c[1] in {'start', 'wait', 'rm'} for c in docker.calls)
    assert executor.execute(**args, stop_running=True)['state'] == 'removed'


def test_collected_bytes_cannot_be_replaced(tmp_path):
    executor, docker, args = setup(tmp_path)
    executor.execute(**args)
    (args['operation_directory'] / 'outputs/raw.csv').write_text('changed')
    with pytest.raises(StateStoreError, match='outputs changed'):
        executor.execute(**args)
