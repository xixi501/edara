"""Harness-owned, offline execution of frozen Python analysis in Docker."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from datetime import datetime, timezone
from typing import Mapping

from .contracts import canonical_json_bytes
from .account_queue import heavy_work
from .store_v2 import StateStoreError, _checked_path


OPERATION_SCHEMA = 'edara.container-operation/v1'
PREPARATION_OPERATION_SCHEMA = 'edara.container-operation/v2'


def _now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def _d_directory(path, *, create=False):
    root = _checked_path(Path(path))
    if not root.is_absolute() or (os.name == 'nt' and root.drive.casefold() != 'd:'):
        raise StateStoreError('Analysis requires an explicit D-drive directory.')
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


class ExecutorUnavailable(StateStoreError):
    """The formal executor cannot currently reach its Docker daemon.

    This is a resumable resource condition, not an experiment failure.  The
    operation journal remains authoritative so a later resume can inspect the
    same container identity instead of creating a replacement.
    """

    reason_code = 'docker_unavailable'


def relative_file(value: str) -> str:
    """One portable path, never a host path or an interpreter option."""
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or '\x00' in value or value.startswith('-')):
        raise StateStoreError('Experiment path must be a portable relative file.')
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in {'..', '.'} for p in value.split('/')) or '' in value.split('/'):
        raise StateStoreError('Experiment path escapes its snapshot.')
    return path.as_posix()


def file_manifest(root: Path) -> list[dict]:
    root = _checked_path(root)
    result = []
    for path in sorted(root.rglob('*')):
        _checked_path(path)
        if path.is_file():
            data = path.read_bytes()
            result.append(dict(path=path.relative_to(root).as_posix(),
                               sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)))
    return result


def _save(path: Path, value: Mapping) -> None:
    temporary = path.with_suffix('.pending')
    with temporary.open('wb') as stream:
        stream.write(canonical_json_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class DockerExperimentExecutor:
    """Create/start/collect a single named container; never start a replacement."""

    def __init__(self, *, executable: Path, context: str, image: str,
                 cpus: float, memory_bytes: int, pids_limit: int,
                 timeout_seconds: int, run_command=subprocess.run):
        if not re.fullmatch(r'(?:[\w./:-]+@)?sha256:[0-9a-f]{64}', image):
            raise StateStoreError('Experiment image must be frozen by digest.')
        if (not context or not 0 < cpus or type(memory_bytes) is not int or memory_bytes <= 0
                or type(pids_limit) is not int or pids_limit <= 0
                or type(timeout_seconds) is not int or timeout_seconds <= 0):
            raise StateStoreError('Container resources must be explicit and positive.')
        self.prefix = [str(executable), '--context', context]
        self.image = image
        self.cpus, self.memory_bytes, self.pids_limit = cpus, memory_bytes, pids_limit
        self.timeout_seconds = timeout_seconds
        self.run_command = run_command

    def _docker(self, *args, timeout=60, check=True):
        try:
            result = self.run_command([*self.prefix, *args], capture_output=True, timeout=timeout)
        except OSError as error:
            raise ExecutorUnavailable('Docker daemon is unavailable.') from error
        if result.returncode:
            detail = (result.stderr or b'').decode('utf-8', errors='replace')
            lowered = detail.casefold()
            if any(marker in lowered for marker in (
                    'cannot connect to the docker api', 'docker_engine',
                    'is the docker daemon running', 'access is denied',
                    'permission denied while trying to connect')):
                raise ExecutorUnavailable('Docker daemon is unavailable: ' + detail)
            if check:
                raise StateStoreError('Docker operation failed: ' + detail)
        return result

    def _inspect(self, name):
        result = self._docker('container', 'inspect', name, check=False)
        if result.returncode:
            # A daemon/permission error is not evidence that creation did not happen.
            if b'No such container' in (result.stderr or b'') or b'No such object' in (result.stderr or b''):
                return None
            raise StateStoreError('Container state is unavailable; keep its operation unresolved.')
        objects = json.loads(result.stdout)
        if not isinstance(objects, list) or len(objects) != 1:
            raise StateStoreError('Docker returned an ambiguous container identity.')
        return objects[0]

    @staticmethod
    def _check_identity(container, record):
        labels = container['Config'].get('Labels') or {}
        if (labels.get('edara.operation') != record['binding_sha256']
                or container['Name'].lstrip('/') != record['container_name']
                or record['container_id'] not in {None, container['Id']}):
            raise StateStoreError('Container does not belong to the frozen operation.')

    @heavy_work
    def execute(self, *, operation_directory: Path, operation_id: str,
                source_directory: Path, source_files: list[dict], input_directory: Path,
                entrypoint: str, arguments: list[str], kind: str,
                card_sha256: str | None = None, stop_running: bool = False,
                preparation_spec_sha256: str | None = None) -> dict:
        preparation = preparation_spec_sha256 is not None
        schema = PREPARATION_OPERATION_SCHEMA if preparation else OPERATION_SCHEMA
        if kind not in ({'preparation'} if preparation else {'trial', 'formal', 'verification'}) or not operation_id:
            raise StateStoreError('Container requires an explicit trial/formal/verification operation identity.')
        entrypoint = relative_file(entrypoint)
        if (entrypoint != ('prepare.py' if preparation else 'analyze.py') or arguments != [
                '--input', '/inputs/manifest.json', '--output', '/outputs/result.json']):
            raise StateStoreError('Analysis requires the fixed analyze.py input/output interface.')
        source = _d_directory(source_directory)
        inputs = _d_directory(input_directory)
        root = _d_directory(operation_directory, create=True)
        if preparation and card_sha256 is not None:
            raise StateStoreError('Preparation cannot pretend to be a collection/card execution.')
        subject_sha = preparation_spec_sha256 if preparation else card_sha256
        if not isinstance(subject_sha, str) or not re.fullmatch('[0-9a-f]{64}', subject_sha):
            raise StateStoreError('Container execution requires a bound card.')
        if file_manifest(source) != source_files or not (source / entrypoint).is_file():
            raise StateStoreError('Source snapshot differs from the recorded implementation.')
        for directory in (source, inputs):
            if directory == root or directory in root.parents or root in directory.parents:
                raise StateStoreError('Code, inputs and operation directories must be separate.')
        binding = dict(operation_id=operation_id, kind=kind, card_sha256=card_sha256,
            source_directory=str(source), source_files=source_files, input_directory=str(inputs),
            input_files=file_manifest(inputs), image=self.image, entrypoint=entrypoint,
            arguments=arguments, context=self.prefix[-1], cpus=self.cpus,
            memory_bytes=self.memory_bytes, pids_limit=self.pids_limit,
            timeout_seconds=self.timeout_seconds)
        if preparation:
            binding.pop('card_sha256')
            binding.update(purpose='preparation', preparation_spec_sha256=preparation_spec_sha256)
        digest = hashlib.sha256(canonical_json_bytes(binding)).hexdigest()
        journal = root / 'operation.json'
        if journal.exists():
            record = json.loads(journal.read_bytes())
            if (record['schema_version'] != schema or record['binding'] != binding
                    or record['binding_sha256'] != digest):
                raise StateStoreError('Cannot reinterpret an existing execution operation.')
        else:
            if any(root.iterdir()):
                raise StateStoreError('New operation directory contains unowned files.')
            record = dict(schema_version=schema, binding=binding, binding_sha256=digest,
                container_name='edara-' + digest, container_id=None, state='intent',
                created_at=_now(), started_at=None, finished_at=None, result=None)
            _save(journal, record)
        outputs, temporary = root / 'outputs', root / 'temporary'
        outputs.mkdir(exist_ok=True)
        temporary.mkdir(exist_ok=True)
        if record['state'] in {'collected', 'removed'}:
            if file_manifest(outputs) != record['result']['output_files']:
                raise StateStoreError('Collected experiment outputs changed.')
            for name in ('stdout', 'stderr'):
                if hashlib.sha256((root / (name + '.log')).read_bytes()).hexdigest() != record['result'][name + '_sha256']:
                    raise StateStoreError('Collected experiment logs changed.')
            if record['state'] == 'collected':
                self._remove_collected(record, journal)
            return record
        container = self._inspect(record['container_name'])
        if container is None:
            if record['state'] != 'intent' or record['container_id'] is not None:
                raise StateStoreError('Previously created container is missing; do not repeat the experiment.')
            mounts = [(source, '/code', True), (inputs, '/inputs', True),
                      (outputs, '/outputs', False), (temporary, '/tmp', False)]
            mount_args = []
            for local, target, readonly in mounts:
                if ',' in str(local):
                    raise StateStoreError('Docker bind source contains an unsupported comma.')
                mount_args += ['--mount', f'type=bind,source={local},target={target}' + (',readonly' if readonly else '')]
            self._docker('container', 'create', '--name', record['container_name'],
                '--label', 'edara.operation=' + digest, '--pull', 'never', '--restart', 'no',
                '--user', '65532:65532', '--read-only', '--network',
                'none', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges:true', '--cpus', str(self.cpus),
                '--memory', str(self.memory_bytes), '--memory-swap', str(self.memory_bytes),
                '--pids-limit', str(self.pids_limit), '--workdir', '/outputs',
                '--env', 'PYTHONDONTWRITEBYTECODE=1', '--env', 'TMPDIR=/tmp',
                *mount_args, '--entrypoint', 'python', self.image, '-I', '/code/' + entrypoint, *arguments)
            container = self._inspect(record['container_name'])
            if container is None:
                raise StateStoreError('Container creation result is unknown.')
        self._check_identity(container, record)
        record['container_id'] = container['Id']
        if record['state'] == 'intent':
            record['state'] = 'created'
            _save(journal, record)
        state = container['State']
        if state['Status'] == 'created' and record['state'] == 'created':
            # Persist the start intent. A crash is resolved by inspect, not a new container.
            record['state'], record['started_at'] = 'starting', _now()
            _save(journal, record)
            self._docker('container', 'start', record['container_id'])
            container = self._inspect(record['container_name'])
            self._check_identity(container, record)
            state = container['State']
        elif state['Status'] == 'created' and record['state'] == 'starting':
            raise StateStoreError('Start outcome is unresolved; inspect the original operation before retrying.')
        if state.get('Running'):
            if record['state'] == 'running' and not stop_running:
                return record  # A restored caller reports the live process instead of launching again.
            record['state'] = 'running'
            _save(journal, record)
            try:
                if stop_running:
                    raise InterruptedError('Explicit container stop requested.')
                self._docker('container', 'wait', record['container_id'], timeout=self.timeout_seconds)
            except (subprocess.TimeoutExpired, KeyboardInterrupt, InterruptedError) as error:
                record['stop_reason'] = 'timed_out' if isinstance(error, subprocess.TimeoutExpired) else 'interrupted'
                _save(journal, record)
                self._docker('container', 'stop', '--time', '10', record['container_id'], timeout=30)
            container = self._inspect(record['container_name'])
            self._check_identity(container, record)
            state = container['State']
        if state.get('Running') or state['Status'] not in {'exited', 'dead'}:
            raise StateStoreError('Experiment container has not reached a confirmed terminal state.')
        logs = self._docker('container', 'logs', record['container_id'])
        (root / 'stdout.log').write_bytes(logs.stdout or b'')
        (root / 'stderr.log').write_bytes(logs.stderr or b'')
        result = dict(exit_code=state['ExitCode'], oom_killed=bool(state.get('OOMKilled')),
            error=state.get('Error', ''), started_at=state.get('StartedAt'), finished_at=state.get('FinishedAt'),
            output_files=file_manifest(outputs), stdout_sha256=hashlib.sha256(logs.stdout or b'').hexdigest(),
            stderr_sha256=hashlib.sha256(logs.stderr or b'').hexdigest(),
            source_unchanged=file_manifest(source) == source_files)
        record.update(state='collected', finished_at=_now(), result=result)
        _save(journal, record)
        self._remove_collected(record, journal)
        return record

    def _remove_collected(self, record, journal):
        container = self._inspect(record['container_name'])
        if container is not None:
            self._check_identity(container, record)
            if container['State'].get('Running'):
                raise StateStoreError('Collected container unexpectedly remains running.')
            self._docker('container', 'rm', record['container_id'])
        record['state'] = 'removed'
        _save(journal, record)
